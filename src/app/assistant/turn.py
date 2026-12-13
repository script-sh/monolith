from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from langgraph.types import interrupt

from src.app.assistant import destinations, displays
from src.app.assistant.gateway import GatewayRefusedError
from src.app.assistant.links import clean_text
from src.app.assistant.roster import SUPERVISOR
from src.app.assistant.store import ChatGoneError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from src.app.assistant.gateway import Answer, ModelGateway
    from src.app.assistant.roster import Roster
    from src.app.assistant.settings import AssistantProcessSettings
    from src.app.assistant.signals import Signals
    from src.app.assistant.store import Lease, Store
    from src.app.assistant.tools import ToolResult, Tools, ToolSpec

PAUSING: Final = frozenset(
    {
        "session_cap",
        "ai_allowance_spent",
        "ai_person_limit_reached",
        "ai_budget_exceeded",
        "ai_insufficient_funds",
        "ai_cost_unknown",
        "ai_invalid_key",
        "ai_unassigned",
        "ai_provider_disabled",
        "ai_providers_disabled",
        "workspace_frozen",
        "operator_paused",
        "turn_message_missing",
        "ai_model_not_allowed",
        "ai_model_unavailable",
    }
)
RETRIED: Final = frozenset(
    {"ai_rate_limited", "ai_provider_down", "ai_allowance_unavailable", "rate_limited"}
)
RETRY_DELAYS: Final = (2.0, 10.0, 30.0)
MAX_RETRY_AFTER: Final = 60.0
MAX_TOOL_OUTPUT: Final = 30_000
MAX_PART_INPUT: Final = 8_000


class TurnEndedError(Exception):
    def __init__(self, kind: str, code: str | None = None) -> None:
        super().__init__(kind)
        self.kind = kind
        self.code = code


@dataclass(slots=True)
class Turn:
    settings: AssistantProcessSettings
    store: Store
    lease: Lease
    turn_id: uuid.UUID
    gateway: ModelGateway
    tools: Tools
    specs: dict[str, ToolSpec]
    signals: Signals
    roster: Roster
    key: str = field(repr=False)
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    retry_delays: tuple[float, ...] = RETRY_DELAYS
    answers_seq: int | None = None

    async def check_live(self) -> None:
        chat = await self.store.chat(self.lease.session_id)
        if chat is None or chat.deleted:
            raise TurnEndedError("gone")
        if chat.stop_requested:
            raise TurnEndedError("stopped")
        if chat.state == "ended":
            raise TurnEndedError("error", "session_ended")

    async def part(self, agent: str | None, kind: str, body: dict[str, Any]) -> None:
        try:
            await self.store.write_part(
                self.lease, self.turn_id, agent, kind, body, self.answers_seq
            )
        except ChatGoneError:
            raise TurnEndedError("gone") from None
        await self.signals.announce(self.lease.session_id)

    async def text_part(self, agent: str, text: str) -> str:
        cleaned = clean_text(text).strip()
        if cleaned:
            await self.part(agent, "text", {"text": cleaned})
        return cleaned

    async def suggestions_part(self, raw: object) -> None:
        items = displays.suggestions(raw)
        if items:
            await self.part(SUPERVISOR, "suggestions", {"items": items})

    def chart(self, params: dict[str, Any], sources: list[str]) -> dict[str, Any]:
        return displays.chart(params, sources)

    def table(self, params: dict[str, Any], sources: list[str]) -> dict[str, Any]:
        return displays.table(params, sources)

    async def model(
        self,
        agent: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str,
    ) -> Answer:
        while True:
            code = await self._attempts(agent, messages, tools, tool_choice)
            if isinstance(code, str):
                interrupt({"reason": code})
                continue
            return code

    async def _attempts(
        self,
        agent: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str,
    ) -> Answer | str:
        attempt = 0
        while True:
            await self.check_live()
            try:
                return await self.gateway.complete(
                    self.key,
                    self.lease.session_id,
                    self.lease.token,
                    agent,
                    messages,
                    tools,
                    tool_choice,
                )
            except GatewayRefusedError as refused:
                if refused.code in PAUSING:
                    return refused.code
                if refused.code in RETRIED:
                    if attempt >= len(self.retry_delays):
                        return refused.code if refused.code != "rate_limited" else "ai_rate_limited"
                    wait = refused.retry_after or self.retry_delays[attempt]
                    attempt += 1
                    await self.sleep(min(wait, MAX_RETRY_AFTER))
                    continue
                if refused.code == "session_required":
                    await self.check_live()
                raise TurnEndedError("error", refused.code) from None

    def listed(self, capabilities: tuple[str, ...]) -> list[str]:
        return [name for name in capabilities if name in self.specs]

    async def capability(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        while True:
            await self.check_live()
            result = await self.tools.call(name, arguments)
            if result.ok or result.code is None:
                return result
            if result.code in PAUSING:
                interrupt({"reason": result.code})
                continue
            if result.code == "session_required":
                await self.check_live()
                raise TurnEndedError("error", result.code)
            return result

    def navigation(self, params: dict[str, Any], seen: list[str]) -> dict[str, Any]:
        return destinations.navigation(
            params.get("destination"),
            params.get("params"),
            params.get("label"),
            seen,
            params.get("focus"),
        )

    def card(self, params: dict[str, Any], seen: list[str]) -> dict[str, Any]:
        return destinations.card(params.get("kind"), params.get("params"), seen)


def shown(value: Any) -> str:
    text = json.dumps(value, default=str)
    return text[:MAX_TOOL_OUTPUT]


def stored_input(arguments: Any) -> Any:
    return (
        arguments
        if len(json.dumps(arguments, default=str)) <= MAX_PART_INPUT
        else {"truncated": True}
    )


def new_turn_id() -> uuid.UUID:
    return uuid.uuid7()
