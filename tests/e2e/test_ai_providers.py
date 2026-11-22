from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from src.app.application.common.ports.ai_models import ProbeOutcome, ProbeResult
from src.app.bootstrap import create_app
from src.app.core.config.settings import AiSettings
from src.app.infrastructure.ai.probe import LangChainProviderProbe
from tests.conftest import settings_for
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_fleet import team
from tests.e2e.test_workspaces import WORKSPACES, invite_and_accept, organization, verified

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import httpx
    from fastapi import FastAPI

    from src.app.application.common.ports.ai_models import ProbeTarget
    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

SEALING_KEY = "ab" * 32
LONG_KEY = "sk-or-v1-9f8e7d6c5b4a3210SECRETVALUE"


@pytest.fixture
def app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    return create_app(
        settings.model_copy(update={"ai": AiSettings(_env_file=None, PROVIDER_KEY=SEALING_KEY)})
    )


def providers(workspace: str) -> str:
    return f"{WORKSPACES}/{workspace}/ai/providers"


async def add(
    client: httpx.AsyncClient, headers: dict[str, str], workspace: str, **body: Any
) -> httpx.Response:
    return await client.post(
        providers(workspace),
        headers=headers,
        json={"kind": "openrouter", "name": "OpenRouter", "api_key": LONG_KEY, **body},
    )


def answering(
    *outcomes: ProbeOutcome,
    seen: list[Any] | None = None,
    check: Callable[[], Awaitable[object]] | None = None,
) -> Any:
    queue = list(outcomes)

    async def probe(self: LangChainProviderProbe, target: ProbeTarget, key: str) -> ProbeResult:
        if seen is not None and check is not None:
            seen.append(await check())
        return ProbeResult(queue.pop(0), 12, "pong", None, None)

    return probe


async def test_a_key_goes_in_sealed_and_never_comes_out(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    monkeypatch.setattr(LangChainProviderProbe, "probe", answering(ProbeOutcome.OK))

    added = await add(client, owner, workspace)
    short = await add(client, owner, workspace, name="Local", api_key="sk-short")
    listed = await client.get(providers(workspace), headers=owner)
    stored = await sql(
        migrated_url,
        f"SELECT position(convert_to('{LONG_KEY}', 'UTF8') IN key_sealed) FROM ai_providers",
    )
    activity = await sql(
        migrated_url, "SELECT details::text FROM workspace_events WHERE action LIKE 'ai_provider.%'"
    )
    first, second = added.json()["id"], short.json()["id"]
    await sql(
        migrated_url,
        f"UPDATE ai_providers SET key_sealed = (SELECT key_sealed FROM ai_providers "
        f"WHERE id = '{first}') WHERE id = '{second}'",
    )
    moved = await client.post(
        f"{providers(workspace)}/{second}/test", headers=owner, json={"model": "m"}
    )
    untouched = await client.post(
        f"{providers(workspace)}/{first}/test", headers=owner, json={"model": "m"}
    )

    assert added.status_code == 201, added.text
    assert (added.json()["key_hint"], short.json()["key_hint"]) == ("ALUE", "")
    for text in (added.text, short.text, listed.text, *(str(row) for row in activity)):
        assert LONG_KEY not in text
        assert "sk-short" not in text
    assert stored == [(0,), (0,)]
    assert moved.status_code == 503
    assert moved.json()["error"]["code"] == "ai_providers_disabled"
    assert untouched.json()["outcome"] == "ok"


async def test_only_an_admin_of_the_workspace_reaches_its_providers(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    editor = await verified(client, mailbox, "editor@example.com", "editor")
    await invite_and_accept(
        client, mailbox, workspace, owner, editor, email="editor@example.com", role="editor"
    )
    stranger = await verified(client, mailbox, "stranger@example.com", "stranger")
    elsewhere = await organization(client, stranger)
    made = (await add(client, owner, workspace)).json()["id"]

    listed = await client.get(providers(workspace), headers=editor)
    added = await add(client, editor, workspace)
    foreign = [
        await client.patch(f"{providers(elsewhere)}/{made}", headers=stranger, json={"name": "x"}),
        await client.delete(f"{providers(elsewhere)}/{made}", headers=stranger),
        await client.post(
            f"{providers(elsewhere)}/{made}/test", headers=stranger, json={"model": "m"}
        ),
    ]

    assert (listed.status_code, added.status_code) == (403, 403)
    assert [answer.status_code for answer in foreign] == [404, 404, 404]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (
            {"kind": "openai_compatible", "base_url": "http://llm.example.com/v1"},
            "ai_invalid_base_url",
        ),
        ({"kind": "openai_compatible", "base_url": "https://10.0.0.1/v1"}, "ai_invalid_base_url"),
        ({"kind": "openai_compatible", "base_url": "https://localhost/v1"}, "ai_invalid_base_url"),
        (
            {"kind": "openai_compatible", "base_url": "https://user:pw@llm.example.com"},
            "ai_invalid_base_url",
        ),
        (
            {"kind": "openai_compatible", "base_url": "https://llm.example.com/v1?x=1"},
            "ai_invalid_base_url",
        ),
        ({"kind": "openai_compatible"}, "ai_invalid_base_url"),
        ({"kind": "openrouter", "base_url": "https://evil.example.com"}, "ai_invalid_base_url"),
        ({"api_key": "sk key with spaces"}, "validation_error"),
    ],
)
async def test_a_provider_that_could_reach_a_private_address_is_refused_at_save(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    body: dict[str, Any],
    code: str,
) -> None:
    owner, workspace = await team(client, mailbox)

    refused = await add(client, owner, workspace, **body)
    stored = await sql(migrated_url, "SELECT count(*) FROM ai_providers")

    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == code
    assert stored == [(0,)]


async def test_status_follows_tests_a_new_key_resets_it_and_no_transaction_waits_on_the_model(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    made = (await add(client, owner, workspace)).json()["id"]
    seen: list[Any] = []

    async def open_transactions() -> object:
        rows = await sql(
            migrated_url,
            "SELECT count(*) FROM pg_stat_activity WHERE state = 'idle in transaction' "
            "AND pid <> pg_backend_pid()",
        )
        return rows[0][0]

    monkeypatch.setattr(
        LangChainProviderProbe,
        "probe",
        answering(
            ProbeOutcome.INSUFFICIENT_FUNDS,
            ProbeOutcome.RATE_LIMITED,
            ProbeOutcome.OK,
            ProbeOutcome.PROVIDER_DOWN,
            seen=seen,
            check=open_transactions,
        ),
    )

    async def test() -> dict[str, Any]:
        answer = await client.post(
            f"{providers(workspace)}/{made}/test", headers=owner, json={"model": "m"}
        )
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    statuses = [(await test())["status"] for _ in range(4)]
    rekeyed = await client.patch(
        f"{providers(workspace)}/{made}", headers=owner, json={"api_key": LONG_KEY + "2"}
    )
    events = await sql(
        migrated_url,
        "SELECT action FROM workspace_events WHERE action LIKE 'ai_provider.%' ORDER BY id",
    )

    assert statuses == ["unfunded", "unfunded", "ok", "down"]
    assert (rekeyed.json()["status"], rekeyed.json()["last_tested_at"]) == ("ok", None)
    assert seen == [0, 0, 0, 0]
    assert [row[0] for row in events] == [
        "ai_provider.added",
        *["ai_provider.tested"] * 4,
        "ai_provider.changed",
    ]


async def test_a_workspace_holds_ten_providers_with_distinct_names(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    made = [await add(client, owner, workspace, name=f"p{index}") for index in range(10)]

    eleventh = await add(client, owner, workspace, name="p10")
    taken = await client.patch(
        f"{providers(workspace)}/{made[0].json()['id']}", headers=owner, json={"name": "p1"}
    )

    assert {answer.status_code for answer in made} == {201}
    assert eleventh.json()["error"]["code"] == "ai_provider_limit"
    assert taken.json()["error"]["code"] == "ai_provider_name_taken"


async def test_without_a_sealing_key_no_provider_can_be_added(
    generating: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await verified(generating, mailbox, "owner@example.com", "owner")
    workspace = await organization(generating, owner)

    refused = await add(generating, owner, workspace)

    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "ai_providers_disabled"


async def test_repointing_a_provider_needs_its_key_again(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W5: an admin who could change the address alone would receive the stored key as a bearer
    token on the next test, or on the next generation routed there."""
    owner, workspace = await team(client, mailbox)
    made = (
        await add(client, owner, workspace, kind="openai_compatible", base_url="https://8.8.8.8/v1")
    ).json()["id"]
    monkeypatch.setattr(LangChainProviderProbe, "probe", answering(ProbeOutcome.OK))
    path = f"{providers(workspace)}/{made}"
    sealed_before = await sql(migrated_url, "SELECT key_sealed FROM ai_providers")

    repointed = await client.patch(path, headers=owner, json={"base_url": "https://1.1.1.1/v1"})
    same = await client.patch(path, headers=owner, json={"base_url": "https://8.8.8.8/v1"})
    rekeyed = await client.patch(
        path, headers=owner, json={"base_url": "https://1.1.1.1/v1", "api_key": LONG_KEY}
    )
    tested = await client.post(f"{path}/test", headers=owner, json={"model": "m"})

    assert repointed.status_code == 422, repointed.text
    assert repointed.json()["error"]["code"] == "ai_key_required"
    assert same.status_code == 200, same.text
    assert rekeyed.status_code == 200, rekeyed.text
    assert await sql(migrated_url, "SELECT key_sealed FROM ai_providers") != sealed_before
    assert tested.json()["outcome"] == "ok"
