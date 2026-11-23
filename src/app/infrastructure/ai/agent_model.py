from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from langchain_core.messages import AIMessage, convert_to_messages
from langchain_core.messages.utils import convert_to_openai_messages

from src.app.application.ai.budget import cost_of_tokens
from src.app.application.common.ports.agent_model import AgentAnswer, AgentModel
from src.app.core.errors.base import ValidationError
from src.app.domain.ai.providers import ProviderKind
from src.app.infrastructure.ai.errors import provider_error
from src.app.infrastructure.ai.usage import cost_in, count_of

if TYPE_CHECKING:
    from collections.abc import Mapping
    from decimal import Decimal

    from src.app.application.common.ports.agent_model import AgentRequest
    from src.app.application.common.ports.ai_models import Caller, Route
    from src.app.infrastructure.ai.model_clients import ModelClients

OFFLINE_TEXT: Final = (
    "The offline model has nothing to say; set a provider to talk to the assistant."
)


class InvalidAgentRequestError(ValidationError):
    code = "invalid_request"

    def __init__(self) -> None:
        super().__init__("The messages or tools are not valid chat messages and function tools.")


def _tool_choice(choice: str, route: Route) -> str:
    if choice == "required" and route.kind is ProviderKind.ANTHROPIC:
        return "any"
    return choice


def _tool_options(choice: str, route: Route) -> dict[str, Any]:
    options: dict[str, Any] = {"tool_choice": _tool_choice(choice, route)}
    if route.kind is not ProviderKind.ANTHROPIC:
        options["parallel_tool_calls"] = False
    return options


def _cost(
    message: AIMessage, route: Route, input_tokens: int, output_tokens: int
) -> Decimal | None:
    reported = cost_in(message.response_metadata)
    if reported is not None and route.kind is ProviderKind.OPENROUTER:
        return reported
    return cost_of_tokens(
        input_tokens, output_tokens, route.input_usd_per_mtok, route.output_usd_per_mtok
    )


class LangChainAgentModel(AgentModel):
    def __init__(self, clients: ModelClients) -> None:
        self._clients = clients

    async def complete(self, route: Route, caller: Caller, request: AgentRequest) -> AgentAnswer:
        if route.offline:
            return AgentAnswer({"role": "assistant", "content": OFFLINE_TEXT}, 0, 0, None)
        try:
            messages = convert_to_messages(request.messages)
        except (ValueError, TypeError, KeyError) as invalid:
            raise InvalidAgentRequestError from invalid
        try:
            async with self._clients.for_(route, caller, temperature=None) as model:
                bound: Any = model
                if request.tools:
                    try:
                        bound = model.bind_tools(
                            request.tools, **_tool_options(request.tool_choice, route)
                        )
                    except (ValueError, TypeError) as invalid:
                        raise InvalidAgentRequestError from invalid
                reply = await bound.ainvoke(messages)
        except Exception as failure:
            kind = "platform" if route.kind is None else route.kind.value
            raise provider_error(failure, kind) from None
        if not isinstance(reply, AIMessage):
            raise provider_error(TypeError("not a message"), "platform")
        usage: Mapping[str, Any] = reply.usage_metadata or {}
        input_tokens = count_of(usage.get("input_tokens")) or 0
        output_tokens = count_of(usage.get("output_tokens")) or 0
        converted = convert_to_openai_messages(reply)
        message = converted if isinstance(converted, dict) else converted[0]
        return AgentAnswer(
            message, input_tokens, output_tokens, _cost(reply, route, input_tokens, output_tokens)
        )
