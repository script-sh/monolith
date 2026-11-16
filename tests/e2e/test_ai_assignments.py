from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from src.app.application.common.ports.ai_models import ProbeOutcome, ProbeResult
from src.app.bootstrap import create_app
from src.app.core.config.settings import AiSettings, GenerationSettings
from src.app.infrastructure.ai.adapters import StructuredAsker
from src.app.infrastructure.ai.answers import Completion
from src.app.infrastructure.ai.probe import LangChainProviderProbe
from tests.conftest import settings_for
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_ai_providers import SEALING_KEY, add, providers
from tests.e2e.test_fleet import team
from tests.e2e.test_playbooks import package
from tests.e2e.test_pull import PLAYBOOKS
from tests.e2e.test_workspaces import WORKSPACES, invite_and_accept, organization, verified

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx
    from fastapi import FastAPI

    from src.app.application.common.ports.ai_models import ProbeTarget
    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

GENERATE = f"{PLAYBOOKS}/generate"
STATUS = "/api/v1/generation"
DAILY_LIMIT = 3
CANNED: dict[str, dict[str, Any]] = {
    "playbook": {"title": "Web", "notes": [], "steps": [{"module": "package", "name": "nginx"}]},
    "explanation": {"summary": "Nginx.", "steps": [{"index": 0, "text": "Installs."}]},
    "analysis": {"verdict": "info", "risk_score": 1, "summary": "Fine.", "findings": []},
}


@pytest.fixture
def app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    return create_app(
        settings.model_copy(
            update={
                "ai": AiSettings(_env_file=None, PROVIDER_KEY=SEALING_KEY),
                "generation": GenerationSettings(
                    _env_file=None,
                    GENERATION_PROVIDER="fake",
                    GENERATION_DAILY_LIMIT=DAILY_LIMIT,
                ),
            }
        )
    )


def assignments(workspace: str) -> str:
    return f"{WORKSPACES}/{workspace}/ai/assignments"


def probing(*outcomes: ProbeOutcome, targets: list[ProbeTarget] | None = None) -> Any:
    queue = list(outcomes)

    async def probe(self: LangChainProviderProbe, target: ProbeTarget, key: str) -> ProbeResult:
        if targets is not None:
            targets.append(target)
        outcome = queue.pop(0) if len(queue) > 1 else queue[0]
        return ProbeResult(outcome, 5, "pong", None, None)

    return probe


def open_transactions(migrated_url: str) -> Callable[[], Any]:
    async def count() -> object:
        rows = await sql(
            migrated_url,
            "SELECT count(*) FROM pg_stat_activity WHERE state = 'idle in transaction' "
            "AND pid <> pg_backend_pid()",
        )
        return rows[0][0]

    return count


def answering_as_the_model(
    monkeypatch: pytest.MonkeyPatch, migrated_url: str, seen: list[tuple[str, object]]
) -> None:
    count = open_transactions(migrated_url)

    async def ask(self: StructuredAsker, *, name: str, **_: Any) -> Completion:
        seen.append((self.route.identity, await count()))
        return Completion(refusal=None, document=dict(CANNED[name]))

    monkeypatch.setattr(StructuredAsker, "ask", ask)


async def assign(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    workspace: str,
    provider: str,
    purpose: str = "generate",
    model: str = "vendor/m1",
    **extra: Any,
) -> httpx.Response:
    return await client.put(
        f"{assignments(workspace)}/{purpose}",
        headers=headers,
        json={"provider_id": provider, "model": model, **extra},
    )


async def provider_in(
    client: httpx.AsyncClient, headers: dict[str, str], workspace: str, **body: Any
) -> str:
    created = await add(client, headers, workspace, **body)
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def test_saving_an_assignment_tests_the_model_first_with_its_own_token_budget(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await provider_in(client, owner, workspace)
    targets: list[ProbeTarget] = []

    monkeypatch.setattr(
        LangChainProviderProbe,
        "probe",
        probing(ProbeOutcome.NO_STRUCTURED_OUTPUT, ProbeOutcome.OK, targets=targets),
    )
    refused = await assign(client, owner, workspace, provider, max_output_tokens=2048)
    nothing = await client.get(assignments(workspace), headers=owner)
    saved = await assign(client, owner, workspace, provider, max_output_tokens=2048)
    defaulted = await assign(client, owner, workspace, provider, "explain")
    removed = [
        await client.delete(f"{assignments(workspace)}/generate", headers=owner) for _ in range(2)
    ]
    events = await sql(
        migrated_url, "SELECT action FROM workspace_events WHERE action LIKE 'ai_assignment.%'"
    )

    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "ai_test_failed"
    assert refused.json()["error"]["fields"][0]["code"] == "no_structured_output"
    assert nothing.json() == {"items": []}
    assert (saved.status_code, saved.json()["max_output_tokens"]) == (200, 2048)
    assert [target.max_output_tokens for target in targets] == [2048, 2048, 4096]
    assert defaulted.json()["max_output_tokens"] == 4096
    assert [answer.status_code for answer in removed] == [204, 204]
    assert [row[0] for row in events] == [
        "ai_assignment.set",
        "ai_assignment.set",
        "ai_assignment.removed",
    ]


async def test_an_assignment_refuses_a_disabled_or_foreign_provider_and_a_non_admin(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, workspace = await team(client, mailbox)
    editor = await verified(client, mailbox, "editor@example.com", "editor")
    await invite_and_accept(
        client, mailbox, workspace, owner, editor, email="editor@example.com", role="editor"
    )
    stranger = await verified(client, mailbox, "stranger@example.com", "stranger")
    elsewhere = await organization(client, stranger)
    foreign = await provider_in(client, stranger, elsewhere)
    mine = await provider_in(client, owner, workspace)
    targets: list[ProbeTarget] = []
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK, targets=targets))
    await client.patch(f"{providers(workspace)}/{mine}", headers=owner, json={"disabled": True})

    disabled = await assign(client, owner, workspace, mine)
    other = await assign(client, owner, workspace, foreign)
    by_editor = [
        await assign(client, editor, workspace, mine),
        await client.get(assignments(workspace), headers=editor),
        await client.delete(f"{assignments(workspace)}/generate", headers=editor),
    ]

    assert (disabled.status_code, disabled.json()["error"]["code"]) == (
        409,
        "ai_provider_is_disabled",
    )
    assert (other.status_code, other.json()["error"]["code"]) == (404, "ai_provider_not_found")
    assert [answer.status_code for answer in by_editor] == [403, 403, 403]
    assert targets == []


async def test_saving_and_testing_draw_on_one_allowance_of_ten_a_minute(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await provider_in(client, owner, workspace)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    for _ in range(5):
        tested = await client.post(
            f"{providers(workspace)}/{provider}/test", headers=owner, json={"model": "m"}
        )
        assert tested.status_code == 200
    for _ in range(5):
        assert (await assign(client, owner, workspace, provider)).status_code == 200

    limited = await assign(client, owner, workspace, provider)

    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) > 0


async def test_a_provider_in_use_stays_and_a_workspace_with_both_can_still_be_purged(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await provider_in(client, owner, workspace)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    await assign(client, owner, workspace, provider)

    refused = await client.delete(f"{providers(workspace)}/{provider}", headers=owner)
    still = await sql(migrated_url, "SELECT count(*) FROM ai_providers, ai_assignments")
    await sql(migrated_url, f"DELETE FROM workspaces WHERE id = '{workspace}'")
    remaining = await sql(
        migrated_url,
        "SELECT (SELECT count(*) FROM ai_providers), (SELECT count(*) FROM ai_assignments)",
    )

    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "ai_provider_in_use")
    assert still == [(1,)]
    assert remaining == [(0, 0)]


async def test_a_workspace_route_costs_no_personal_quota_and_holds_no_transaction(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    viewer = await verified(client, mailbox, "viewer@example.com", "viewer")
    await invite_and_accept(
        client, mailbox, workspace, owner, viewer, email="viewer@example.com", role="viewer"
    )
    provider = await provider_in(client, owner, workspace)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    await assign(client, owner, workspace, provider)
    seen: list[tuple[str, object]] = []
    answering_as_the_model(monkeypatch, migrated_url, seen)
    body = {"description": "nginx", "os_target": "ubuntu", "workspace_id": workspace}

    answers = [
        await client.post(GENERATE, headers=owner, json=body) for _ in range(DAILY_LIMIT + 2)
    ]
    on_workspace = await client.get(STATUS, headers=owner, params={"workspace": workspace})
    refused = await client.post(GENERATE, headers=viewer, json=body)
    personal = await client.post(
        GENERATE, headers=owner, json={"description": "git", "os_target": "ubuntu"}
    )

    assert {answer.status_code for answer in answers} == {200}
    assert {answer.json()["remaining"] for answer in answers} == {None}
    assert [row[1] for row in seen] == [0] * len(answers)
    assert {row[0] for row in seen} == {f"openrouter:vendor/m1@{provider}"}
    assert on_workspace.json() == {
        "available": True,
        "daily_limit": None,
        "used": None,
        "source": "workspace",
        "model": "vendor/m1",
    }
    assert refused.status_code == 403
    assert (personal.status_code, personal.json()["remaining"]) == (200, DAILY_LIMIT - 1)
    assert len(seen) == len(answers)


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ("disabled_at = now()", 503, "ai_provider_disabled"),
        ("status = 'unfunded'", 402, "ai_insufficient_funds"),
        ("status = 'invalid'", 503, "ai_invalid_key"),
    ],
)
async def test_a_provider_that_cannot_serve_refuses_writes_and_reads_quietly_no(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    status: int,
    code: str,
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await provider_in(client, owner, workspace)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    for purpose in ("generate", "explain", "analyze"):
        await assign(client, owner, workspace, provider, purpose)
    created = await client.post(
        PLAYBOOKS,
        headers=owner,
        json={
            "title": "Box",
            "os_target": "ubuntu",
            "steps": [package("git")],
            "workspace_id": workspace,
        },
    )
    version = created.json()["current_version"]["id"]
    seen: list[tuple[str, object]] = []
    answering_as_the_model(monkeypatch, migrated_url, seen)
    await sql(migrated_url, f"UPDATE ai_providers SET {change}")

    generated = await client.post(
        GENERATE,
        headers=owner,
        json={"description": "nginx", "os_target": "ubuntu", "workspace_id": workspace},
    )
    explained = await client.post(f"/api/v1/versions/{version}/explain", headers=owner)
    state = await client.get(STATUS, headers=owner, params={"workspace": workspace})
    routes = await client.get(f"{WORKSPACES}/{workspace}/ai/routes", headers=owner)
    analysis = await client.get(f"/api/v1/versions/{version}/analysis", headers=owner)

    assert [generated.status_code, explained.status_code] == [status, status]
    assert generated.json()["error"]["code"] == explained.json()["error"]["code"] == code
    assert seen == []
    assert state.json()["available"] is False
    generate_route = next(item for item in routes.json()["items"] if item["purpose"] == "generate")
    assert (generate_route["source"], generate_route["usable"]) == ("workspace", False)
    assert (analysis.status_code, analysis.json()["status"]) == (200, "unavailable")


async def test_without_a_sealing_key_a_workspace_route_is_refused_and_reads_stay_quiet(
    generating: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner = await verified(generating, mailbox, "owner@example.com", "owner")
    workspace = await organization(generating, owner)
    await sql(
        migrated_url,
        "INSERT INTO ai_providers (id, workspace_id, kind, name, key_sealed, key_hint, "
        f"created_at, updated_at) VALUES ('{'1' * 8}-1111-1111-1111-{'1' * 12}', '{workspace}', "
        "'openrouter', 'P', 'x', '', now(), now())",
    )
    await sql(
        migrated_url,
        "INSERT INTO ai_assignments (workspace_id, purpose, provider_id, model, updated_at) "
        f"VALUES ('{workspace}', 'generate', '{'1' * 8}-1111-1111-1111-{'1' * 12}', 'm', now())",
    )

    generated = await generating.post(
        GENERATE,
        headers=owner,
        json={"description": "nginx", "os_target": "ubuntu", "workspace_id": workspace},
    )
    routes = await generating.get(f"{WORKSPACES}/{workspace}/ai/routes", headers=owner)

    assert generated.status_code == 503
    assert generated.json()["error"]["code"] == "ai_providers_disabled"
    assert routes.status_code == 200
    by_purpose = {item["purpose"]: item for item in routes.json()["items"]}
    assert (by_purpose["generate"]["source"], by_purpose["generate"]["usable"]) == (
        "workspace",
        False,
    )
    assert (by_purpose["explain"]["source"], by_purpose["explain"]["usable"]) == ("platform", True)
    assert (by_purpose["agent"]["source"], by_purpose["agent"]["usable"]) == ("platform", True)


async def test_an_explanation_on_a_workspace_route_is_cached_per_model_and_holds_no_transaction(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, workspace = await team(client, mailbox)
    provider = await provider_in(client, owner, workspace)
    monkeypatch.setattr(LangChainProviderProbe, "probe", probing(ProbeOutcome.OK))
    created = await client.post(
        PLAYBOOKS,
        headers=owner,
        json={
            "title": "Box",
            "os_target": "ubuntu",
            "steps": [package("git")],
            "workspace_id": workspace,
        },
    )
    explain = f"/api/v1/versions/{created.json()['current_version']['id']}/explain"
    seen: list[tuple[str, object]] = []
    answering_as_the_model(monkeypatch, migrated_url, seen)

    answers = []
    for model in ("vendor/m1", "vendor/m1", "vendor/m2"):
        await assign(client, owner, workspace, provider, "explain", model)
        answers.append(await client.post(explain, headers=owner))

    assert [answer.status_code for answer in answers] == [200, 200, 200]
    assert [answer.json()["cached"] for answer in answers] == [False, True, False]
    assert {answer.json()["remaining"] for answer in answers} == {None}
    assert seen == [
        (f"openrouter:vendor/m1@{provider}", 0),
        (f"openrouter:vendor/m2@{provider}", 0),
    ]
