"""Any OpenAI-compatible Chat Completions endpoint (`GENERATION_SPEC.md`, the OpenAI adapter).

`strict: false`: strict mode requires every property to be required and forbids defaults, which
would mean a second hand-kept copy of every module schema. The schema steers the model; the use
case's own validation is the check.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import openai
from openai import AsyncOpenAI

from src.app.application.common.ports.step_generator import (
    GeneratorAnswer,
    GeneratorUnavailableError,
    StepGenerator,
)
from src.app.infrastructure.generation.prompt import answer_schema, system_prompt, user_prompt

if TYPE_CHECKING:
    from src.app.application.common.ports.step_generator import GenerationRequest

MAX_OUTPUT_TOKENS = 4096


class OpenAiStepGenerator(StepGenerator):
    def __init__(
        self, *, api_key: str, base_url: str | None, model: str, timeout_seconds: float
    ) -> None:
        self._client = AsyncOpenAI(
            api_key=api_key, base_url=base_url, timeout=timeout_seconds, max_retries=1
        )
        self._model = model

    @property
    def available(self) -> bool:
        return True

    async def generate(self, request: GenerationRequest) -> GeneratorAnswer:
        try:
            completion = await self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": system_prompt()},
                    {"role": "user", "content": user_prompt(request)},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "playbook",
                        "strict": False,
                        "schema": answer_schema(),
                    },
                },
                max_tokens=MAX_OUTPUT_TOKENS,
                temperature=0.2,
            )
        except openai.APIStatusError as failed:
            raise GeneratorUnavailableError(f"provider answered {failed.status_code}") from None
        except openai.APIError as failed:
            raise GeneratorUnavailableError(type(failed).__name__) from None

        if not completion.choices:
            raise GeneratorUnavailableError("provider answered with no choices")
        message = completion.choices[0].message
        if message.refusal:
            return GeneratorAnswer(refusal=message.refusal)
        return _envelope(message.content)


def _envelope(content: str | None) -> GeneratorAnswer:
    """Only an answer that is not a JSON object is the provider's failure. A JSON object with the
    wrong field types is the model's mistake, and becomes empty fields the repair loop reports
    back to it."""
    try:
        document: Any = json.loads(content or "")
    except json.JSONDecodeError:
        raise GeneratorUnavailableError("provider answer is not JSON") from None
    if not isinstance(document, dict):
        raise GeneratorUnavailableError("provider answer is not a JSON object")

    title = document.get("title")
    notes = document.get("notes")
    steps = document.get("steps")
    refusal = document.get("refusal")
    return GeneratorAnswer(
        title=title if isinstance(title, str) else "",
        notes=tuple(note for note in notes if isinstance(note, str))
        if isinstance(notes, list)
        else (),
        steps=tuple(steps) if isinstance(steps, list) else (),
        refusal=refusal if isinstance(refusal, str) and refusal.strip() else None,
    )
