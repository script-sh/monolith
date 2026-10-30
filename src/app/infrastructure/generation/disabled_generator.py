from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.common.ports.script_explainer import ScriptExplainer
from src.app.application.common.ports.step_generator import GeneratorDisabledError, StepGenerator

if TYPE_CHECKING:
    from src.app.application.common.ports.script_explainer import (
        ExplanationAnswer,
        ExplanationRequest,
    )
    from src.app.application.common.ports.step_generator import GenerationRequest, GeneratorAnswer


class DisabledStepGenerator(StepGenerator):
    """The default (`GENERATION_SPEC.md` D9): a deployment without a key says so instead of
    serving canned output."""

    @property
    def available(self) -> bool:
        return False

    async def generate(self, request: GenerationRequest) -> GeneratorAnswer:
        raise GeneratorDisabledError


class DisabledScriptExplainer(ScriptExplainer):
    @property
    def available(self) -> bool:
        return False

    @property
    def identity(self) -> str:
        return "disabled"

    async def explain(self, request: ExplanationRequest) -> ExplanationAnswer:
        raise GeneratorDisabledError
