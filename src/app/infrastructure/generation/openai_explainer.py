from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.common.ports.script_explainer import (
    ExplanationAnswer,
    ScriptExplainer,
    StepExplanation,
)
from src.app.infrastructure.generation.openai_generator import refusal_of, text, texts
from src.app.infrastructure.generation.prompt import (
    explain_system_prompt,
    explain_user_prompt,
    explanation_schema,
)

if TYPE_CHECKING:
    from src.app.application.common.ports.script_explainer import ExplanationRequest
    from src.app.infrastructure.generation.openai_generator import OpenAiClient


class OpenAiScriptExplainer(ScriptExplainer):
    def __init__(self, client: OpenAiClient) -> None:
        self._client = client

    @property
    def available(self) -> bool:
        return True

    @property
    def identity(self) -> str:
        return f"openai:{self._client.model}"

    async def explain(self, request: ExplanationRequest) -> ExplanationAnswer:
        completion = await self._client.complete(
            system=explain_system_prompt(),
            user=explain_user_prompt(request),
            name="explanation",
            schema=explanation_schema(),
        )
        refusal = refusal_of(completion)
        if refusal is not None:
            return ExplanationAnswer(refusal=refusal)
        steps = completion.document.get("steps")
        return ExplanationAnswer(
            summary=text(completion.document, "summary"),
            steps=tuple(
                StepExplanation(item["index"], item["text"])
                for item in (steps if isinstance(steps, list) else [])
                if isinstance(item, dict)
                and isinstance(item.get("index"), int)
                and not isinstance(item.get("index"), bool)
                and isinstance(item.get("text"), str)
            ),
            cautions=texts(completion.document, "cautions"),
        )
