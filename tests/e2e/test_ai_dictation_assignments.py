from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from src.app.application.common.ports.ai_models import ProbeOutcome
from src.app.bootstrap import create_app
from src.app.core.config.settings import AiSettings, GenerationSettings
from src.app.infrastructure.ai.probe import LangChainProviderProbe
from src.app.infrastructure.ai.transcription_probe import OpenAiTranscriptionProbe
from tests.conftest import settings_for
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_ai_assignments import assign, assignments, probing, provider_in
from tests.e2e.test_ai_providers import SEALING_KEY
from tests.e2e.test_fleet import team
from tests.e2e.test_workspaces import WORKSPACES

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from src.app.application.common.ports.ai_models import ProbeTarget
    from src.app.infrastructure.ai.clients import ModelSpec
    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration


@pytest.fixture
def app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    return create_app(
        settings.model_copy(
            update={
                "ai": AiSettings(_env_file=None, PROVIDER_KEY=SEALING_KEY),
                "generation": GenerationSettings(_env_file=None, GENERATION_PROVIDER="fake"),
            }
        )
    )


def transcribing(text: object, specs: list[ModelSpec]) -> Any:
    async def transcribe(self: OpenAiTranscriptionProbe, spec: ModelSpec) -> object:
        specs.append(spec)
        return text

    return transcribe


async def dictation_provider(
    client: httpx.AsyncClient, owner: dict[str, str], workspace: str, kind: str = "openai"
) -> str:
    return await provider_in(client, owner, workspace, kind=kind, name=f"Dictation {kind}")


async def test_dictation_goes_only_to_a_transcribing_kind_and_is_refused_before_any_probe(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, workspace = await team(client, mailbox)
    specs: list[ModelSpec] = []
    chats: list[ProbeTarget] = []
    monkeypatch.setattr(OpenAiTranscriptionProbe, "_transcribe", transcribing("", specs))
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK, targets=chats))
    refused = []
    for kind in ("anthropic", "openrouter"):
        provider = await dictation_provider(client, owner, workspace, kind)
        refused.append(await assign(client, owner, workspace, provider, "transcribe"))

    assert [answer.status_code for answer in refused] == [422, 422]
    assert {answer.json()["error"]["code"] for answer in refused} == {"ai_purpose_unsupported"}
    assert {answer.json()["error"]["fields"][0]["field"] for answer in refused} == {"provider_id"}
    assert (specs, chats) == ([], [])
    assert (await client.get(assignments(workspace), headers=owner)).json() == {"items": []}


@pytest.mark.parametrize(
    ("purpose", "extra"),
    [
        ("transcribe", {"input_usd_per_mtok": "1", "output_usd_per_mtok": "2"}),
        ("transcribe", {"max_output_tokens": 2048}),
        ("transcribe", {"usd_per_minute": "0.00001"}),
        ("transcribe", {"usd_per_minute": "-1"}),
        ("generate", {"usd_per_minute": "0.006"}),
    ],
)
async def test_prices_belong_to_their_purpose_and_a_minute_price_has_four_decimals(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    monkeypatch: pytest.MonkeyPatch,
    purpose: str,
    extra: dict[str, Any],
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await dictation_provider(client, owner, workspace)
    specs: list[ModelSpec] = []
    monkeypatch.setattr(OpenAiTranscriptionProbe, "_transcribe", transcribing("", specs))
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))

    refused = await assign(client, owner, workspace, provider, purpose, **extra)

    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "validation_error"
    assert specs == []


async def test_saving_dictation_sends_the_audio_probe_through_the_pinned_client_and_records_it(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await dictation_provider(client, owner, workspace)
    specs: list[ModelSpec] = []
    chats: list[ProbeTarget] = []
    monkeypatch.setattr(OpenAiTranscriptionProbe, "_transcribe", transcribing("", specs))
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK, targets=chats))

    saved = await assign(
        client,
        owner,
        workspace,
        provider,
        "transcribe",
        "gpt-4o-mini-transcribe",
        usd_per_minute="0.006",
    )
    listed = await client.get(assignments(workspace), headers=owner)
    recorded = await sql(
        migrated_url,
        f"SELECT purpose, audio_ms, cost_usd, input_tokens FROM ai_usage "
        f"WHERE workspace_id = '{workspace}'",
    )
    stored = await sql(
        migrated_url,
        "SELECT usd_per_minute, input_usd_per_mtok, output_usd_per_mtok FROM ai_assignments "
        f"WHERE workspace_id = '{workspace}'",
    )

    assert saved.status_code == 200, saved.text
    assert saved.json()["usd_per_minute"] == "0.006"
    assert listed.json()["items"][0]["purpose"] == "transcribe"
    assert chats == []
    assert [(spec.pinned, spec.max_retries, spec.model) for spec in specs] == [
        (True, 0, "gpt-4o-mini-transcribe")
    ]
    assert [(row[0], row[1], float(str(row[2])), row[3]) for row in recorded] == [
        ("test", 1000, 0.0001, None)
    ]
    assert [(float(str(row[0])), row[1], row[2]) for row in stored] == [(0.006, None, None)]


async def test_a_transcription_that_answers_without_text_is_not_saved(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await dictation_provider(client, owner, workspace)
    monkeypatch.setattr(OpenAiTranscriptionProbe, "_transcribe", transcribing(None, []))

    refused = await assign(client, owner, workspace, provider, "transcribe", usd_per_minute="0.006")

    assert refused.status_code == 422
    assert refused.json()["error"]["fields"][0]["code"] == "no_structured_output"
    assert (await client.get(assignments(workspace), headers=owner)).json() == {"items": []}


async def test_a_budget_needs_the_minute_price_of_dictation_and_a_priced_row_does_not_block_it(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await dictation_provider(client, owner, workspace)
    monkeypatch.setattr(OpenAiTranscriptionProbe, "_transcribe", transcribing("", []))
    budget = f"{WORKSPACES}/{workspace}/ai/budget"
    await assign(client, owner, workspace, provider, "transcribe")

    blocked = await client.put(budget, headers=owner, json={"daily_usd": "5"})
    await assign(client, owner, workspace, provider, "transcribe", usd_per_minute="0.006")
    allowed = await client.put(budget, headers=owner, json={"daily_usd": "5"})
    unpriced = await assign(client, owner, workspace, provider, "transcribe")

    assert blocked.status_code == 422
    assert blocked.json()["error"]["code"] == "ai_budget_needs_cost"
    assert allowed.status_code == 200
    assert unpriced.status_code == 422
    assert unpriced.json()["error"]["code"] == "ai_budget_needs_cost"


async def test_routes_and_usage_answer_with_a_dictation_row_and_its_audio_seconds(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    await sql(
        migrated_url,
        "INSERT INTO ai_usage (id, workspace_id, purpose, source, model, outcome, audio_ms) "
        f"VALUES (gen_random_uuid(), '{workspace}', 'transcribe', 'workspace', 'm', 'ok', 60500), "
        f"(gen_random_uuid(), '{workspace}', 'transcribe', 'workspace', 'm', 'ok', 30001)",
    )

    routes = await client.get(f"{WORKSPACES}/{workspace}/ai/routes", headers=owner)
    usage = await client.get(f"{WORKSPACES}/{workspace}/ai/usage", headers=owner)

    assert routes.status_code == 200
    by_purpose = {item["purpose"]: item for item in routes.json()["items"]}
    assert (by_purpose["transcribe"]["source"], by_purpose["transcribe"]["usable"]) == (
        "none",
        False,
    )
    assert usage.status_code == 200
    assert [
        (line["purpose"], line["calls"], line["audio_seconds"]) for line in usage.json()["items"]
    ] == [("transcribe", 2, 91)]
