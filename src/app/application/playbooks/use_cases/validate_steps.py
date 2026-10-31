"""A dry run: the whole gate over a candidate version, nothing stored (`GROUNDWORK_SPEC.md` V).

The loop a generator needs - produce, check, repair - and the "Check" button an editor needs. A
gate refusal is the answer here rather than an error, so it is returned, not raised.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.application.playbooks.services.step_assembly import assemble_steps, parse_targets
from src.app.domain.compiler.variables import required_variables
from src.app.domain.playbooks.errors.gate_errors import GateFailedError
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import RawShellPayload, TemplatePayload

if TYPE_CHECKING:
    from collections.abc import Sequence

    from src.app.application.playbooks.dto.commands import NewStepCommand
    from src.app.application.playbooks.services.gate import PublishGate
    from src.app.application.playbooks.services.validate_throttle import ValidateThrottle
    from src.app.core.errors.base import FieldError
    from src.app.domain.users.value_objects.user_id import UserId


@dataclass(frozen=True, slots=True)
class ValidationDTO:
    ok: bool
    findings: tuple[FieldError, ...]
    script: str | None
    required_variables: tuple[str, ...]


class ValidateSteps:
    def __init__(self, gate: PublishGate, throttle: ValidateThrottle) -> None:
        self._gate = gate
        self._throttle = throttle

    async def execute(
        self,
        actor: UserId,
        *,
        targets: Sequence[str],
        context: StepContext | None,
        steps: Sequence[NewStepCommand],
    ) -> ValidationDTO:
        await self._throttle.check(actor)
        return await self.run(targets=targets, context=context, steps=steps)

    async def run(
        self,
        *,
        targets: Sequence[str],
        context: StepContext | None,
        steps: Sequence[NewStepCommand],
    ) -> ValidationDTO:
        """Unthrottled, for a caller that meters itself - generation runs this once per attempt
        under its own quota."""
        parsed = parse_targets(targets)
        version_context = context or StepContext()
        canonical, version_steps = assemble_steps(steps)

        try:
            script, payloads = await self._gate.preview(
                targets=parsed,
                version_context=version_context,
                version_steps=version_steps,
                canonical=canonical,
            )
        except GateFailedError as refused:
            return ValidationDTO(
                ok=False, findings=tuple(refused.fields), script=None, required_variables=()
            )

        envs = [version_context.env or {}, *(step.context.env or {} for step in version_steps)]
        scripts = [payload.script for payload in payloads if isinstance(payload, RawShellPayload)]
        templates = [p.content for p in payloads if isinstance(p, TemplatePayload)]
        return ValidationDTO(
            ok=True,
            findings=(),
            script=script,
            required_variables=tuple(required_variables(envs, scripts, templates)),
        )
