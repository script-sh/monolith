from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from decimal import Decimal

    from src.app.application.common.ports.ai_models import Caller, Route


@dataclass(frozen=True, slots=True)
class AgentRequest:
    agent: str
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    tool_choice: str


@dataclass(frozen=True, slots=True)
class AgentAnswer:
    message: dict[str, Any]
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None


class AgentModel(ABC):
    @abstractmethod
    async def complete(
        self, route: Route, caller: Caller, request: AgentRequest
    ) -> AgentAnswer: ...
