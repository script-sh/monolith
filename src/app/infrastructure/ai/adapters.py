from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from src.app.application.common.ports.ai_models import AiAdapters, ProviderError
from src.app.application.common.ports.script_explainer import (
    ExplanationAnswer,
    ScriptExplainer,
    StepExplanation,
)
from src.app.application.common.ports.step_generator import GeneratorAnswer, StepGenerator
from src.app.application.common.ports.version_analyzer import (
    AnalysisAnswer,
    AnalyzerFinding,
    VersionAnalyzer,
)
from src.app.domain.ai.providers import ProviderFailure, ProviderKind
from src.app.infrastructure.ai.answers import Completion, integer, refusal_of, text, texts
from src.app.infrastructure.ai.clients import DEFAULT_TEMPERATURE
from src.app.infrastructure.ai.errors import (
    mentions_temperature,
    provider_error,
    rejects_the_request,
)
from src.app.infrastructure.generation.fake_analyzer import FakeVersionAnalyzer
from src.app.infrastructure.generation.fake_explainer import FakeScriptExplainer
from src.app.infrastructure.generation.fake_generator import FakeStepGenerator
from src.app.infrastructure.generation.prompt import (
    analysis_schema,
    analysis_system_prompt,
    analysis_user_prompt,
    answer_schema,
    explain_system_prompt,
    explain_user_prompt,
    explanation_schema,
    system_prompt,
    user_prompt,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from langchain_core.language_models import BaseChatModel

    from src.app.application.common.ports.ai_models import Caller, Route
    from src.app.application.common.ports.script_explainer import ExplanationRequest
    from src.app.application.common.ports.step_generator import GenerationRequest, Turn
    from src.app.application.common.ports.version_analyzer import AnalysisRequest
    from src.app.infrastructure.ai.model_clients import ModelClients


RESPONSE_FORMAT: Final = "json_schema"
FORCED_TOOL: Final = "function_calling"
NATIVE_FORMAT: Final = "native_format"
MAX_ADJUSTMENTS: Final = 2


def _messages(system: str, user: str, history: Sequence[Turn]) -> list[BaseMessage]:
    earlier: list[BaseMessage] = [
        AIMessage(content=turn.content)
        if turn.role == "assistant"
        else HumanMessage(content=turn.content)
        for turn in history
    ]
    return [SystemMessage(content=system), *earlier, HumanMessage(content=user)]


def _completion(answer: Any) -> Completion:
    if not isinstance(answer, dict):
        raise ProviderError(ProviderFailure.PROVIDER_DOWN)
    raw = answer.get("raw")
    refusal = (getattr(raw, "additional_kwargs", None) or {}).get("refusal")
    if isinstance(refusal, str) and refusal:
        return Completion(refusal=refusal, document={})
    parsed = answer.get("parsed")
    if not isinstance(parsed, dict):
        raise ProviderError(ProviderFailure.PROVIDER_DOWN)
    return Completion(refusal=None, document=parsed)


class StructuredAsker:
    def __init__(self, clients: ModelClients, route: Route, caller: Caller) -> None:
        self._clients = clients
        self.route = route
        self.caller = caller
        self._temperature: float | None = DEFAULT_TEMPERATURE
        self._method = _method_for(route)

    async def ask(
        self,
        *,
        system: str,
        user: str,
        name: str,
        schema: dict[str, Any],
        history: Sequence[Turn] = (),
    ) -> Completion:
        messages = _messages(system, user, history)
        named = {**schema, "title": name}
        attempts_left = MAX_ADJUSTMENTS
        while True:
            try:
                return await self._once(messages, named)
            except Exception as failure:
                if attempts_left > 0 and self._adjust(failure):
                    attempts_left -= 1
                    continue
                kind = "platform" if self.route.kind is None else self.route.kind.value
                raise provider_error(failure, kind) from None

    def _adjust(self, failure: Exception) -> bool:
        if self._temperature is not None and mentions_temperature(failure):
            self._temperature = None
            return True
        if not rejects_the_request(failure):
            return False
        if self._method == RESPONSE_FORMAT:
            self._method = FORCED_TOOL
            return True
        if self._method == FORCED_TOOL and self.route.kind is ProviderKind.ANTHROPIC:
            self._method = NATIVE_FORMAT
            return True
        return False

    async def _once(self, messages: list[BaseMessage], schema: dict[str, Any]) -> Completion:
        async with self._clients.for_(
            self.route, self.caller, temperature=self._temperature
        ) as model:
            answer = await _structured(model, self._method, schema).ainvoke(messages)
        return _completion(answer)


def _method_for(route: Route) -> str:
    if route.kind is not ProviderKind.ANTHROPIC:
        return RESPONSE_FORMAT
    return FORCED_TOOL if route.forced_tools else NATIVE_FORMAT


def _structured(model: BaseChatModel, method: str, schema: dict[str, Any]) -> Any:
    if method == NATIVE_FORMAT:
        return model.with_structured_output(schema, method="json_schema", include_raw=True)
    if method == FORCED_TOOL:
        return model.with_structured_output(schema, method=FORCED_TOOL, include_raw=True)
    return model.with_structured_output(
        schema, method="json_schema", strict=False, include_raw=True
    )


class LangChainStepGenerator(StepGenerator):
    def __init__(self, asker: StructuredAsker) -> None:
        self._asker = asker

    @property
    def available(self) -> bool:
        return True

    async def generate(self, request: GenerationRequest) -> GeneratorAnswer:
        completion = await self._asker.ask(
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


class LangChainScriptExplainer(ScriptExplainer):
    def __init__(self, asker: StructuredAsker, identity: str) -> None:
        self._asker = asker
        self._identity = identity

    @property
    def available(self) -> bool:
        return True

    @property
    def identity(self) -> str:
        return self._identity

    async def explain(self, request: ExplanationRequest) -> ExplanationAnswer:
        completion = await self._asker.ask(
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
                StepExplanation(index, item["text"])
                for item in (steps if isinstance(steps, list) else [])
                if isinstance(item, dict)
                and (index := integer(item.get("index"))) is not None
                and isinstance(item.get("text"), str)
            ),
            cautions=texts(completion.document, "cautions"),
        )


def _finding(item: Any) -> AnalyzerFinding | None:
    if not isinstance(item, dict) or not isinstance(item.get("message"), str):
        return None
    return AnalyzerFinding(
        step_index=integer(item.get("step_index")),
        severity=str(item.get("severity", "")),
        category=str(item.get("category", "")),
        message=item["message"],
    )


class LangChainVersionAnalyzer(VersionAnalyzer):
    def __init__(self, asker: StructuredAsker, identity: str) -> None:
        self._asker = asker
        self._identity = identity

    @property
    def available(self) -> bool:
        return True

    @property
    def identity(self) -> str:
        return self._identity

    async def analyze(self, request: AnalysisRequest) -> AnalysisAnswer:
        completion = await self._asker.ask(
            system=analysis_system_prompt(),
            user=analysis_user_prompt(request),
            name="analysis",
            schema=analysis_schema(),
        )
        document = completion.document
        raw = document.get("findings")
        items = raw if isinstance(raw, list) else []
        return AnalysisAnswer(
            verdict=text(document, "verdict") or "info",
            risk_score=integer(document.get("risk_score")) or 0,
            summary=text(document, "summary"),
            findings=tuple(
                finding for finding in (_finding(item) for item in items) if finding is not None
            ),
        )


class ModelAdapters(AiAdapters):
    def __init__(self, clients: ModelClients) -> None:
        self._clients = clients

    def generator(self, route: Route, caller: Caller) -> StepGenerator:
        if route.offline:
            return FakeStepGenerator()
        return LangChainStepGenerator(StructuredAsker(self._clients, route, caller))

    def explainer(self, route: Route, caller: Caller) -> ScriptExplainer:
        if route.offline:
            return FakeScriptExplainer()
        return LangChainScriptExplainer(
            StructuredAsker(self._clients, route, caller), route.identity
        )

    def analyzer(self, route: Route, caller: Caller) -> VersionAnalyzer:
        if route.offline:
            return FakeVersionAnalyzer()
        return LangChainVersionAnalyzer(
            StructuredAsker(self._clients, route, caller), route.identity
        )
