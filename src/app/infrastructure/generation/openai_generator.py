"""Any OpenAI-compatible Chat Completions endpoint (`GENERATION_SPEC.md`, the OpenAI adapter).

`strict: false`: strict mode requires every property to be required and forbids defaults, which
would mean a second hand-kept copy of every module schema. The schema steers the model; the use
case's own validation is the check.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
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
    from collections.abc import Sequence

    from src.app.application.common.ports.step_generator import GenerationRequest, Turn

MAX_OUTPUT_TOKENS = 4096


@dataclass(frozen=True, slots=True)
class Completion:
    refusal: str | None
    document: dict[str, Any]


class OpenAiClient:
    """One client and one error contract for every call that goes to the provider."""

    def __init__(
        self, *, api_key: str, base_url: str | None, model: str, timeout_seconds: float
    ) -> None:
        self._client = AsyncOpenAI(
            api_key=api_key, base_url=base_url, timeout=timeout_seconds, max_retries=1
        )
        self.model = model

    async def complete(
        self,
        *,
        system: str,
        user: str,
        name: str,
        schema: dict[str, Any],
        history: Sequence[Turn] = (),
    ) -> Completion:
        """`history` goes between the rules and the request as ordinary earlier messages, so
        nothing a user wrote ever sits above the system prompt (`REFINE_CHAT_SPEC.md` C3)."""
        messages: list[Any] = [{"role": "system", "content": system}]
        messages += [
            {"role": "assistant" if turn.role == "assistant" else "user", "content": turn.content}
            for turn in history
        ]
        messages.append({"role": "user", "content": user})
        try:
            completion = await self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": name, "strict": False, "schema": schema},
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
            return Completion(refusal=message.refusal, document={})
        return Completion(refusal=None, document=_json_object(message.content))


def _json_object(content: str | None) -> dict[str, Any]:
    """Only an answer that is not a JSON object is the provider's failure. A JSON object with the
    wrong field types is the model's mistake, and the caller reads it as empty fields."""
    try:
        document: Any = json.loads(content or "")
    except json.JSONDecodeError:
        raise GeneratorUnavailableError("provider answer is not JSON") from None
    if not isinstance(document, dict):
        raise GeneratorUnavailableError("provider answer is not a JSON object")
    return document


def text(document: dict[str, Any], key: str) -> str:
    value = document.get(key)
    return value if isinstance(value, str) else ""


def texts(document: dict[str, Any], key: str) -> tuple[str, ...]:
    value = document.get(key)
    return tuple(item for item in value if isinstance(item, str)) if isinstance(value, list) else ()


def refusal_of(completion: Completion) -> str | None:
    if completion.refusal:
        return completion.refusal
    stated = completion.document.get("refusal")
    return stated if isinstance(stated, str) and stated.strip() else None


class OpenAiStepGenerator(StepGenerator):
    def __init__(self, client: OpenAiClient) -> None:
        self._client = client

    @property
    def available(self) -> bool:
        return True

    async def generate(self, request: GenerationRequest) -> GeneratorAnswer:
        completion = await self._client.complete(
            system=system_prompt(),
            user=user_prompt(request),
            name="playbook",
            schema=answer_schema(),
            history=request.history,
        )
        refusal = refusal_of(completion)
        if refusal is not None:
            return GeneratorAnswer(refusal=refusal)
        steps = completion.document.get("steps")
        return GeneratorAnswer(
            title=text(completion.document, "title"),
            notes=texts(completion.document, "notes"),
            steps=tuple(steps) if isinstance(steps, list) else (),
        )
