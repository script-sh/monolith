from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from dishka import Scope
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from src.app.application.ai.agent_route import AgentRoute
from src.app.application.capabilities import CAPABILITIES
from src.app.application.capabilities.gate import CapabilityGate
from src.app.application.capabilities.pipeline import InvokeCapability
from src.app.application.common.ports.assistant_sessions import AssistantSessions
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.bootstrap import create_app
from src.app.core.config.settings import AiSettings, GenerationSettings
from src.app.domain.operators.operator import (
    OperatorEventLog,
    OperatorRepository,
    RiskClass,
    new_key,
)
from src.app.domain.users.entities.api_token import hash_secret
from src.app.domain.workspaces.repositories import WorkspaceRepository
from tests.conftest import settings_for
from tests.e2e.chat_model_setup import allowed
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_ai_assignments import provider_in
from tests.e2e.test_change_requests import GateResolver
from tests.e2e.test_fleet import enrol, team
from tests.e2e.test_machines import machine_token
from tests.e2e.test_operators import DOUBLES, code, create, invoke
from tests.e2e.test_pull import package
from tests.e2e.test_workspaces import (
    WORKSPACES,
    invite_and_accept,
    member_id,
    team_playbook,
    verified,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

REQUESTS = "/api/v1/change-requests"


@dataclass(frozen=True)
class Person:
    headers: dict[str, str]
    id: int


@dataclass(frozen=True)
class Crew:
    workspace: str
    owner: Person
    operator: str
    key: str
    members: dict[str, Person]


async def assistant_of(migrated_url: str, workspace: str) -> str:
    rows = await sql(
        migrated_url,
        f"SELECT id FROM operators WHERE workspace_id = '{workspace}' "
        "AND kind = 'assistant' AND revoked_at IS NULL",
    )
    assert len(rows) == 1
    return str(rows[0][0])


async def keyed(migrated_url: str, operator_id: str) -> str:
    secret = new_key()
    await sql(
        migrated_url,
        "INSERT INTO operator_keys (id, operator_id, hash, prefix) VALUES "
        f"(gen_random_uuid(), '{operator_id}', '{hash_secret(secret)}', '{secret[:12]}')",
    )
    return secret


async def chat(
    migrated_url: str,
    workspace: str,
    user_id: int,
    operator_id: str,
    *,
    state: str = "active",
    **columns: str,
) -> uuid.UUID:
    session = uuid.uuid7()
    names = [
        "id",
        "workspace_id",
        "user_id",
        "operator_id",
        "title",
        "state",
        "allotment_usd",
        "allotment_tokens",
        "grant_usd",
        "grant_tokens",
        *columns,
    ]
    values = [
        f"'{session}'",
        f"'{workspace}'",
        str(user_id),
        f"'{operator_id}'",
        "'a chat'",
        f"'{state}'",
        "1",
        "500000",
        "1",
        "500000",
        *columns.values(),
    ]
    await sql(
        migrated_url,
        f"INSERT INTO assistant.sessions ({', '.join(names)}) VALUES ({', '.join(values)})",
    )
    await lease_turn(migrated_url, session, workspace, user_id)
    return session


async def lease_turn(
    migrated_url: str,
    session: uuid.UUID,
    workspace: str,
    user_id: int,
    *,
    token: uuid.UUID | None = None,
    created: str = "now()",
) -> uuid.UUID:
    """A running wake-up for the chat, as the process holds one during a turn; its lease token is
    the chat's id unless given, which is what `invoke` and `listed` send by default."""
    lease = session if token is None else token
    await sql(
        migrated_url,
        "INSERT INTO assistant.wakeups (id, session_id, workspace_id, user_id, state, "
        f"lease_token, lease_until, created_at) VALUES (gen_random_uuid(), '{session}', "
        f"'{workspace}', {user_id}, 'running', '{lease}', now() + interval '1 hour', {created})",
    )
    return lease


async def crew_of(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, *roles: str
) -> Crew:
    owner, workspace = await team(client, mailbox)
    operator = await assistant_of(migrated_url, workspace)
    members: dict[str, Person] = {}
    for index, role in enumerate(roles):
        name = f"{role}{index}"
        headers = await verified(client, mailbox, f"{name}@example.com", name)
        await invite_and_accept(
            client, mailbox, workspace, owner, headers, email=f"{name}@example.com", role=role
        )
        members[name] = Person(headers, await member_id(client, headers))
    return Crew(
        workspace,
        Person(owner, await member_id(client, owner)),
        operator,
        await keyed(migrated_url, operator),
        members,
    )


async def listed(
    app: FastAPI, key: str, session_id: uuid.UUID | None, lease: uuid.UUID | None = None
) -> set[str]:
    async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
        gate = await scope.get(CapabilityGate)
        admission = await gate.admit(key)
        assert admission is not None
        views = await gate.listable(admission, session_id, lease or session_id)
        return {view.name for view in views}


async def test_an_assistant_key_acts_only_in_a_live_chat_of_its_workspace_with_a_member(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor")
    person = crew.members["editor0"]
    other = (
        await client.post(WORKSPACES, headers=crew.owner.headers, json={"name": "Other"})
    ).json()
    foreign = await chat(
        migrated_url,
        other["id"],
        crew.owner.id,
        await assistant_of(migrated_url, other["id"]),
    )
    ended = await chat(migrated_url, crew.workspace, person.id, crew.operator, state="ended")
    deleted = await chat(migrated_url, crew.workspace, person.id, crew.operator, deleted_at="now()")
    stopped = await chat(
        migrated_url, crew.workspace, person.id, crew.operator, stop_requested_at="now()"
    )
    left = await chat(migrated_url, crew.workspace, person.id, crew.operator)
    await sql(
        migrated_url,
        f"DELETE FROM workspace_members WHERE workspace_id = '{crew.workspace}' "
        f"AND user_id = {person.id}",
    )
    alive = await chat(migrated_url, crew.workspace, crew.owner.id, crew.operator)

    for session_id in (None, uuid.uuid4(), foreign, ended, deleted, stopped, left):
        assert await listed(app, crew.key, session_id) == set()
        refused = await invoke(app, crew.key, "list_modules", session_id=session_id)
        assert code(refused) == "session_required"
    assert "list_modules" in await listed(app, crew.key, alive)
    answered = await invoke(app, crew.key, "list_modules", session_id=alive)
    assert answered.ok
    recorded = await sql(
        migrated_url,
        f"SELECT session_id FROM operator_events WHERE operator_id = '{crew.operator}' "
        "AND outcome = 'ok'",
    )
    assert recorded == [(alive,)]


async def test_the_session_header_changes_nothing_for_an_external_key(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    made = await create(client, crew.owner.headers, crew.workspace, risk_ceiling="propose")
    key = made["secret"]
    chat_id = await chat(migrated_url, crew.workspace, crew.owner.id, crew.operator)

    bare = await listed(app, key, None)

    assert bare
    assert await listed(app, key, chat_id) == bare
    assert await listed(app, key, uuid.uuid4()) == bare
    assert (await invoke(app, key, "list_modules", session_id=uuid.uuid4())).ok


async def test_a_chat_is_capped_by_its_persons_live_role_and_a_demotion_caps_the_next_call(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "viewer", "editor")
    viewer, editor = crew.members["viewer0"], crew.members["editor1"]
    as_viewer = await chat(migrated_url, crew.workspace, viewer.id, crew.operator)
    as_editor = await chat(migrated_url, crew.workspace, editor.id, crew.operator)
    reads = {name for name, cls in CAPABILITIES.items() if cls.risk is RiskClass.READ}
    proposals = {name for name, cls in CAPABILITIES.items() if cls.risk is RiskClass.PROPOSE}
    steps = {"steps": [package("nginx")]}

    viewer_tools = await listed(app, crew.key, as_viewer)
    editor_tools = await listed(app, crew.key, as_editor)
    denied = await invoke(app, crew.key, "validate_steps", steps, session_id=as_viewer)
    allowed = await invoke(app, crew.key, "validate_steps", steps, session_id=as_editor)
    await sql(
        migrated_url,
        f"UPDATE workspace_members SET role = 'viewer' WHERE user_id = {editor.id} "
        f"AND workspace_id = '{crew.workspace}'",
    )
    demoted = await invoke(app, crew.key, "validate_steps", steps, session_id=as_editor)

    assert viewer_tools == reads
    assert editor_tools == reads | proposals
    assert code(denied) == "risk_exceeded"
    assert denied.error is not None
    assert denied.error["bound"] == "session cap read"
    assert allowed.ok
    assert code(demoted) == "risk_exceeded"
    assert await listed(app, crew.key, as_editor) == reads


async def open_in_chat(
    app: FastAPI,
    crew: Crew,
    playbook: str,
    session_id: uuid.UUID,
    *added: str,
    supersedes: str | None = None,
) -> Any:
    return await invoke(
        app,
        crew.key,
        "open_change_request",
        {
            "playbook_id": playbook,
            "steps": [package("nginx"), *(package(name) for name in added)],
            "rationale": "needed",
            **({} if supersedes is None else {"supersedes": supersedes}),
        },
        session_id=session_id,
    )


async def test_no_chat_withdraws_or_supersedes_anothers_request_not_even_an_admins(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor", "editor", "admin")
    alice, bob, admin = (crew.members[name] for name in ("editor0", "editor1", "admin2"))
    playbook, _ = await team_playbook(client, crew.owner.headers, crew.workspace, private=True)
    as_alice = await chat(migrated_url, crew.workspace, alice.id, crew.operator)
    as_bob = await chat(migrated_url, crew.workspace, bob.id, crew.operator)
    as_admin = await chat(migrated_url, crew.workspace, admin.id, crew.operator)

    asked = await open_in_chat(app, crew, playbook, as_alice, "curl")
    assert asked.ok, asked.error
    request_id = str(asked.output["change_request_id"]) if asked.output else ""
    shown = await client.get(f"{REQUESTS}/{request_id}", headers=crew.owner.headers)
    withdrawn = await invoke(
        app,
        crew.key,
        "withdraw_change_request",
        {"change_request_id": request_id},
        session_id=as_bob,
    )
    superseded = await open_in_chat(app, crew, playbook, as_bob, "git", supersedes=request_id)
    still = await sql(
        migrated_url,
        f"SELECT state, requested_for_user_id FROM change_requests WHERE id = '{request_id}'",
    )
    pending = await sql(
        migrated_url,
        f"SELECT count(*) FROM change_requests WHERE workspace_id = '{crew.workspace}'",
    )
    by_admin = await open_in_chat(app, crew, playbook, as_admin, "git", supersedes=request_id)
    after = await sql(migrated_url, f"SELECT state FROM change_requests WHERE id = '{request_id}'")
    own = await open_in_chat(app, crew, playbook, as_alice, "jq")
    own_id = str(own.output["change_request_id"]) if own.output else ""
    by_owner = await invoke(
        app,
        crew.key,
        "withdraw_change_request",
        {"change_request_id": own_id},
        session_id=as_alice,
    )

    assert shown.json()["requested_for"] == {"user_id": alice.id, "username": "editor0"}
    assert code(withdrawn) == "out_of_scope"
    assert withdrawn.error is not None
    assert withdrawn.error["bound"] == "session"
    assert code(superseded) == "out_of_scope"
    assert still == [("pending", alice.id)]
    assert pending == [(1,)]
    assert code(by_admin) == "out_of_scope"
    assert after == [("pending",)]
    assert by_owner.ok, by_owner.error


async def test_per_person_limits_share_one_operator_without_sharing_a_person(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor", "editor")
    alice, bob = crew.members["editor0"], crew.members["editor1"]
    limited = await client.patch(
        f"/api/v1/operators/{crew.operator}",
        headers=crew.owner.headers,
        json={"limits": {"calls_per_minute": 2, "open_change_requests": 1}},
    )
    assert limited.status_code == 200, limited.text
    playbook, _ = await team_playbook(client, crew.owner.headers, crew.workspace, private=True)
    as_alice = await chat(migrated_url, crew.workspace, alice.id, crew.operator)
    as_bob = await chat(migrated_url, crew.workspace, bob.id, crew.operator)

    first = await invoke(app, crew.key, "list_modules", session_id=as_alice)
    second = await invoke(app, crew.key, "list_modules", session_id=as_alice)
    third = await invoke(app, crew.key, "list_modules", session_id=as_alice)
    bobs = await invoke(app, crew.key, "list_modules", session_id=as_bob)

    assert (first.ok, second.ok) == (True, True)
    assert code(third) == "rate_limited"
    assert bobs.ok

    roomy = await client.patch(
        f"/api/v1/operators/{crew.operator}",
        headers=crew.owner.headers,
        json={"limits": {"calls_per_minute": 100, "open_change_requests": 1}},
    )
    assert roomy.status_code == 200, roomy.text
    alices_first = await open_in_chat(app, crew, playbook, as_alice, "curl")
    alices_second = await open_in_chat(app, crew, playbook, as_alice, "git")
    bobs_first = await open_in_chat(app, crew, playbook, as_bob, "jq")

    assert alices_first.ok, alices_first.error
    assert code(alices_second) == "conflict"
    assert alices_second.error is not None
    assert alices_second.error["bound"] == "open_change_requests"
    assert bobs_first.ok, bobs_first.error


async def test_a_person_removed_while_the_gate_runs_opens_nothing(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url, "editor")
    person = crew.members["editor0"]
    playbook, _ = await team_playbook(client, crew.owner.headers, crew.workspace, private=True)
    session_id = await chat(migrated_url, crew.workspace, person.id, crew.operator)

    async def removed() -> None:
        await sql(
            migrated_url,
            f"DELETE FROM workspace_members WHERE workspace_id = '{crew.workspace}' "
            f"AND user_id = {person.id}",
        )

    async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
        result = await InvokeCapability(
            await scope.get(OperatorRepository),
            await scope.get(OperatorEventLog),
            await scope.get(WorkspaceRepository),
            GateResolver(scope, removed),
            await scope.get(RateLimiter),
            await scope.get(UnitOfWork),
            await scope.get(AssistantSessions),
            await scope.get(AgentRoute),
            DOUBLES,
        ).execute(
            crew.key,
            "open_change_request",
            {
                "playbook_id": playbook,
                "steps": [package("nginx"), package("curl")],
                "rationale": "racing",
            },
            session_id=session_id,
            lease_token=session_id,
        )

    assert code(result) == "session_required"
    assert await sql(
        migrated_url,
        f"SELECT count(*) FROM change_requests WHERE workspace_id = '{crew.workspace}'",
    ) == [(0,)]


@pytest.fixture
def agent_app(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> FastAPI:
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    return create_app(
        settings.model_copy(
            update={
                "ai": AiSettings(
                    _env_file=None, PROVIDER_KEY="ab" * 32, PLATFORM_AI_FALLBACK_AGENT=False
                ),
                "generation": GenerationSettings(_env_file=None, GENERATION_PROVIDER="fake"),
            }
        )
    )


@pytest.fixture
async def agent_client(agent_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with (
        agent_app.router.lifespan_context(agent_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=agent_app), base_url="https://testserver"
        ) as opened,
    ):
        yield opened


async def test_facts_reach_the_model_only_when_a_model_will_read_them_and_never_hide_from_others(
    agent_app: FastAPI,
    agent_client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crew = await crew_of(agent_client, mailbox, migrated_url)
    token = await machine_token(agent_client, crew.owner.headers, crew.workspace)
    machine = await enrol(agent_client, token["token"], "web-1", "role=web")
    external = await create(agent_client, crew.owner.headers, crew.workspace, risk_ceiling="read")
    session_id = await chat(migrated_url, crew.workspace, crew.owner.id, crew.operator)
    ask = {"machine_id": machine["machine_id"]}

    stripped = await invoke(agent_app, crew.key, "get_machine", ask, session_id=session_id)
    outside = await invoke(agent_app, external["secret"], "get_machine", ask)
    owned = await provider_in(agent_client, crew.owner.headers, crew.workspace)
    await allowed(agent_client, crew.owner.headers, crew.workspace, owned, migrated_url)
    kept = await invoke(agent_app, crew.key, "get_machine", ask, session_id=session_id)

    assert stripped.output is not None
    assert stripped.output["facts"] is None
    assert stripped.output["machine"]["name"] == "web-1"
    assert outside.output is not None
    assert outside.output["facts"]["hostname"] == "web-1"
    assert kept.output is not None
    assert "hostname" not in kept.output["facts"]
    assert kept.output["facts"]["os"]["id"] == outside.output["facts"]["os"]["id"]


async def test_in_a_chat_the_model_capabilities_run_as_the_person_and_stop_at_the_allotment(
    agent_app: FastAPI, agent_client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(agent_client, mailbox, migrated_url)
    _, version = await team_playbook(agent_client, crew.owner.headers, crew.workspace, private=True)
    external = await create(
        agent_client, crew.owner.headers, crew.workspace, risk_ceiling="propose"
    )
    roomy = await chat(migrated_url, crew.workspace, crew.owner.id, crew.operator)
    in_dollars = await chat(
        migrated_url, crew.workspace, crew.owner.id, crew.operator, spent_usd="1"
    )
    in_tokens = await chat(
        migrated_url, crew.workspace, crew.owner.id, crew.operator, spent_output_tokens="500000"
    )
    ask = {"description": "install nginx"}

    as_person = await invoke(agent_app, crew.key, "generate_steps", ask, session_id=roomy)
    outside = await invoke(agent_app, external["secret"], "generate_steps", ask)
    results = [
        await invoke(agent_app, crew.key, name, raw, session_id=session_id)
        for session_id in (in_dollars, in_tokens)
        for name, raw in (
            ("generate_steps", ask),
            ("explain_version", {"version_id": version}),
        )
    ]
    reading = await invoke(agent_app, crew.key, "list_modules", session_id=in_dollars)

    assert as_person.ok, as_person.error
    assert code(outside) == "ai_unassigned"
    assert [code(result) for result in results] == ["session_cap"] * 4
    assert reading.ok


async def test_a_chat_call_checks_its_session_on_the_connection_it_already_holds(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    session = await chat(migrated_url, crew.workspace, crew.owner.id, crew.operator)
    engine = await app.state.dishka_container.get(AsyncEngine)
    held = {"now": 0, "most": 0}

    def out(*_: Any) -> None:
        held["now"] += 1
        held["most"] = max(held["most"], held["now"])

    def back(*_: Any) -> None:
        held["now"] -= 1

    event.listen(engine.sync_engine.pool, "checkout", out)
    event.listen(engine.sync_engine.pool, "checkin", back)
    try:
        answer = await invoke(app, crew.key, "list_playbooks", {}, session_id=session)
        names = await listed(app, crew.key, session)
    finally:
        event.remove(engine.sync_engine.pool, "checkout", out)
        event.remove(engine.sync_engine.pool, "checkin", back)

    assert answer.error is None, answer.error
    assert "list_playbooks" in names
    assert held["most"] == 1


async def test_a_playbook_turn_proposes_but_never_targets_machines(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    crew = await crew_of(client, mailbox, migrated_url)
    session = await chat(migrated_url, crew.workspace, crew.owner.id, crew.operator)
    await sql(migrated_url, f"UPDATE assistant.sessions SET last_seq = 1 WHERE id = '{session}'")
    await sql(
        migrated_url,
        "INSERT INTO assistant.messages (session_id, seq, workspace_id, role, kind, body) "
        f"VALUES ('{session}', 1, '{crew.workspace}', 'person', 'text', "
        '\'{"schema": 1, "text": "draft it", "mode": "playbook"}\')',
    )
    await sql(
        migrated_url,
        f"UPDATE assistant.wakeups SET message_seq = 1 WHERE session_id = '{session}'",
    )

    def proposal(rollout: dict[str, Any] | None) -> dict[str, Any]:
        body: dict[str, Any] = {"title": "nginx", "steps": [package("nginx")], "rationale": "why"}
        return body if rollout is None else {**body, "rollout": rollout}

    rollouts: list[dict[str, Any]] = [{"selector": ""}, {"machine_ids": []}]
    targeted = [
        await invoke(app, crew.key, "propose_playbook", proposal(r), session_id=session)
        for r in rollouts
    ]
    plain = await invoke(app, crew.key, "propose_playbook", proposal({}), session_id=session)
    names = await listed(app, crew.key, session)

    assert [code(result) for result in targeted] == ["mode_restricted"] * 2
    assert plain.error is None, plain.error
    assert "request_drift_check" not in names
    assert "propose_playbook" in names
