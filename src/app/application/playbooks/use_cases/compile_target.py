"""One version as Bash, a Dockerfile or cloud-init, for its owner (`COMPILE_TARGETS_SPEC.md`).

Derived on demand rather than stored: a version is immutable, so a target is a pure function of
things that never change. The Dockerfile goes back through the whole gate first (T2).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pydantic import TypeAdapter

from src.app.application.playbooks.dto.commands import NewStepCommand
from src.app.core.errors.base import FieldError
from src.app.domain.compiler.ansible import compile_ansible
from src.app.domain.compiler.targets import (
    Target,
    TargetFinding,
    compile_cloud_init,
    compile_dockerfile,
)
from src.app.domain.playbooks.errors.playbook_errors import VersionNotCompiledError
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import StepPayload

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.playbooks.dto.playbook_dto import VersionDTO
    from src.app.application.playbooks.services.validate_throttle import ValidateThrottle
    from src.app.application.playbooks.use_cases.read_playbooks import GetVersion
    from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
    from src.app.domain.playbooks.repositories.compiled_script_repository import (
        CompiledScriptRepository,
    )

_PAYLOADS: Final[TypeAdapter[StepPayload]] = TypeAdapter(StepPayload)

_MEDIA_TYPES: Final[dict[Target, str]] = {
    Target.BASH: "text/x-shellscript",
    Target.DOCKERFILE: "text/plain",
    Target.CLOUD_INIT: "text/cloud-config",
    Target.ANSIBLE: "application/yaml",
}


@dataclass(frozen=True, slots=True)
class TargetDTO:
    target: Target
    ok: bool
    content: str | None
    filename: str
    media_type: str
    findings: tuple[FieldError, ...]


def _filename(target: Target, version_number: int) -> str:
    match target:
        case Target.BASH:
            return f"playbook-v{version_number}.sh"
        case Target.DOCKERFILE:
            return "Dockerfile"
        case Target.CLOUD_INIT:
            return f"cloud-init-v{version_number}.yaml"
        case Target.ANSIBLE:
            return f"playbook-v{version_number}.yml"


def _field(finding: TargetFinding) -> FieldError:
    field = "steps" if finding.step_index is None else f"steps.{finding.step_index}"
    return FieldError(field=field, code=finding.code, message=finding.message)


class CompileTarget:
    def __init__(
        self,
        version: GetVersion,
        compiled: CompiledScriptRepository,
        validate: ValidateSteps,
        throttle: ValidateThrottle,
    ) -> None:
        self._version = version
        self._compiled = compiled
        self._validate = validate
        self._throttle = throttle

    async def execute(self, actor: Principal, version_id: VersionId, target: Target) -> TargetDTO:
        version = await self._version.execute(actor, version_id)
        stored = await self._compiled.get(version_id)
        if stored is None:
            raise VersionNotCompiledError

        match target:
            case Target.BASH:
                return _answer(target, version, stored.script, ())
            case Target.CLOUD_INIT:
                result = compile_cloud_init(
                    version_id=version_id,
                    version_number=version.version_number,
                    targets=Targets.of(OsTarget(t) for t in version.targets),
                    script=stored.script,
                    required_variables=version.required_variables,
                )
                return _answer(
                    target, version, result.content, tuple(_field(f) for f in result.findings)
                )
            case Target.DOCKERFILE | Target.ANSIBLE:
                await self._throttle.check(actor.user_id)
                return await self._from_fragments(target, version)

    async def _from_fragments(self, target: Target, version: VersionDTO) -> TargetDTO:
        """T2, A2: built from the step fragments and checked again by the whole gate."""
        context = StepContext.model_validate(dict(version.context))
        steps = [
            (
                StepContext.model_validate(dict(step.context)),
                _PAYLOADS.validate_python(dict(step.payload)),
            )
            for step in version.steps
        ]
        checked = await self._validate.run(
            targets=version.targets,
            context=context,
            steps=[
                NewStepCommand(payload=payload, context=step_context)
                for step_context, payload in steps
            ],
        )
        if not checked.ok:
            return _answer(target, version, None, checked.findings)
        compile_to = compile_ansible if target is Target.ANSIBLE else compile_dockerfile
        result = compile_to(
            version_id=VersionId(version.id),
            version_number=version.version_number,
            targets=Targets.of(OsTarget(t) for t in version.targets),
            version_context=context,
            steps=steps,
            required_variables=version.required_variables,
        )
        return _answer(target, version, result.content, tuple(_field(f) for f in result.findings))


def _answer(
    target: Target, version: VersionDTO, content: str | None, findings: tuple[FieldError, ...]
) -> TargetDTO:
    return TargetDTO(
        target=target,
        ok=content is not None,
        content=content,
        filename=_filename(target, version.version_number),
        media_type=_MEDIA_TYPES[target],
        findings=findings,
    )
