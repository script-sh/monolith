from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import pytest

from tests.ai_doubles import FakeChat
from tests.e2e.chat_model_setup import chat_models, listed
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_ai_assignments import provider_in
from tests.e2e.test_assistant_gate import chat
from tests.e2e.test_assistant_model_gateway import (
    app,
    ask,
    chat_row,
    crew,
    error_code,
    gateway,
    provider,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from uuid import UUID

    import httpx
    from langchain_core.language_models import BaseChatModel

    from tests.e2e.conftest import Mailbox
    from tests.e2e.test_assistant_model_gateway import Provider
    from tests.e2e.test_mcp_transport import Running

pytestmark = pytest.mark.integration

__all__ = ["app", "gateway", "provider"]


class Seen:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []


class Recording(FakeChat):
    seen: Any = None

    def bind_tools(self, *_: Any, **options: Any) -> Any:
        self.seen.calls[-1]["tool_choice"] = options.get("tool_choice")
        return self


def recording(seen: Seen) -> Any:
    @asynccontextmanager
    async def chat_model(
        spec: Any, transport: Any, *, callbacks: Any = None, extra_body: Any = None, **_: Any
    ) -> AsyncIterator[BaseChatModel]:
        seen.calls.append({"model": spec.model, "effort": spec.effort, "extra_body": extra_body})
        yield Recording(reply={"ok": True}, callbacks=callbacks, seen=seen)

    return chat_model


async def leased(migrated_url: str, session: UUID) -> None:
    await sql(
        migrated_url,
        f"DELETE FROM assistant.wakeups WHERE session_id = '{session}' AND state = 'running'",
    )
    await sql(
        migrated_url,
        "UPDATE assistant.wakeups SET state = 'running', lease_token = session_id, "
        f"lease_until = now() + interval '1 hour' WHERE session_id = '{session}' "
        "AND state = 'queued'",
    )


async def test_a_message_picks_its_model_and_effort_and_a_model_taken_off_the_list_pauses(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    gateway: Running,
    provider: Provider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await crew(client, mailbox, migrated_url)
    owner = team.owner.headers
    session = await chat(migrated_url, team.workspace, team.owner.id, team.operator)
    owned = await provider_in(client, owner, team.workspace)
    await listed(migrated_url, owned, "vendor/think", effort="true", forced_tools="false")
    added = await client.post(
        chat_models(team.workspace),
        headers=owner,
        json={"provider_id": owned, "model": "vendor/think"},
    )
    assert added.status_code == 201, added.text
    messages = f"/api/v1/assistant/sessions/{session}/messages"
    picked = {"provider_id": owned, "id": "vendor/think"}
    refusals = [
        await client.post(messages, headers=owner, json=body)
        for body in (
            {"text": "go", "model": {"provider_id": owned, "id": "vendor/other"}},
            {"text": "go", "effort": "high"},
            {"text": "go", "model": {"platform": True}, "effort": "low"},
        )
    ]
    posted = await client.post(
        messages, headers=owner, json={"text": "go", "model": picked, "effort": "high"}
    )
    assert posted.status_code == 202, posted.text
    await leased(migrated_url, session)
    seen = Seen()
    monkeypatch.setattr("src.app.infrastructure.ai.model_clients.chat_model", recording(seen))

    answered = await ask(gateway, team.key, session, tool_choice="required", tools=[TOOL])
    await sql(
        migrated_url,
        "UPDATE ai_model_catalog SET effort = false, effort_style = NULL "
        f"WHERE provider_id = '{owned}'",
    )
    dropped = await ask(gateway, team.key, session)
    removed = await client.delete(
        f"{chat_models(team.workspace)}/{added.json()['id']}", headers=owner
    )
    refused = await ask(gateway, team.key, session)

    assert [(r.status_code, r.json()["error"]["code"]) for r in refusals] == [
        (422, "ai_model_not_allowed"),
        (422, "ai_effort_unsupported"),
        (422, "ai_effort_unsupported"),
    ]
    assert answered.status_code == 200, answered.text
    assert dropped.status_code == 200, dropped.text
    assert seen.calls[0] == {
        "model": "vendor/think",
        "effort": None,
        "extra_body": {"usage": {"include": True}, "reasoning": {"effort": "high"}},
        "tool_choice": "auto",
    }
    assert seen.calls[1]["extra_body"] == {"usage": {"include": True}}
    assert removed.status_code == 204
    assert error_code(refused) == "ai_model_not_allowed"
    assert len(seen.calls) == 2
    assert (await chat_row(migrated_url, session))[:2] == ("paused", "ai_model_not_allowed")


TOOL = {"type": "function", "function": {"name": "t", "parameters": {"type": "object"}}}
