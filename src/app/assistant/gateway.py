from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

import httpx

if TYPE_CHECKING:
    import uuid

SESSION_HEADER: Final = "X-Assistant-Session"
LEASE_HEADER: Final = "X-Assistant-Lease"
PATH: Final = "/assistant/model"


class GatewayRefusedError(Exception):
    def __init__(self, code: str, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class Answer:
    message: dict[str, Any]
    input_tokens: int
    output_tokens: int


class ModelGateway:
    def __init__(self, client: httpx.AsyncClient, base_url: str) -> None:
        self._client = client
        self._url = base_url.rstrip("/") + PATH

    async def complete(
        self,
        key: str,
        session_id: uuid.UUID,
        lease_token: uuid.UUID,
        agent: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str,
    ) -> Answer:
        body: dict[str, Any] = {"agent": agent, "messages": messages, "tool_choice": tool_choice}
        if tools:
            body["tools"] = tools
        else:
            body["tool_choice"] = "auto"
        try:
            response = await self._client.post(
                self._url,
                json=body,
                headers={
                    "Authorization": f"Bearer {key}",
                    SESSION_HEADER: str(session_id),
                    LEASE_HEADER: str(lease_token),
                },
            )
        except httpx.HTTPError:
            raise GatewayRefusedError("ai_provider_down", "The gateway did not answer.") from None
        if response.status_code == 200:
            return _answer(response)
        raise _refusal(response)


def _answer(response: httpx.Response) -> Answer:
    try:
        payload = response.json()
        usage = payload["usage"]
        return Answer(
            dict(payload["message"]), int(usage["input_tokens"]), int(usage["output_tokens"])
        )
    except ValueError, KeyError, TypeError:
        raise GatewayRefusedError(
            "ai_provider_down", "The gateway sent an unreadable answer."
        ) from None


def _refusal(response: httpx.Response) -> GatewayRefusedError:
    code = "unauthenticated" if response.status_code == 401 else "ai_provider_down"
    message = "The gateway refused the call."
    try:
        error = response.json()["error"]
        code, message = str(error["code"]), str(error["message"])
    except ValueError, KeyError, TypeError:
        pass
    retry = response.headers.get("Retry-After")
    wait = float(retry) if retry is not None and retry.replace(".", "", 1).isdigit() else None
    return GatewayRefusedError(code, message, wait)
