from __future__ import annotations

import asyncio
import secrets
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from dishka import Scope
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from src.app.application.ai.agent_route import AgentRoute
from src.app.application.capabilities import CAPABILITIES
from src.app.application.capabilities.base import Capability, CapabilityModel
from src.app.application.capabilities.pipeline import CallResult, InvokeCapability
from src.app.application.common.ports.assistant_sessions import AssistantSessions
from src.app.application.common.ports.capability_resolver import CapabilityResolver
from src.app.application.common.ports.rate_limiter import (
    RateLimitDecision,
    RateLimiter,
    RateLimiterUnavailableError,
)
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.domain.operators.errors import OperatorRefusedError
from src.app.domain.operators.operator import OperatorEventLog, OperatorRepository, RiskClass
from src.app.domain.workspaces.repositories import WorkspaceRepository
from tests.e2e.test_access_tokens import bearer, sql
from tests.e2e.test_fleet import enrol, team
from tests.e2e.test_machines import machine_token
from tests.e2e.test_policies import set_policy
from tests.e2e.test_workspaces import WORKSPACES, organization, team_playbook

if TYPE_CHECKING:
    import uuid
    from collections.abc import Awaitable, Callable

    import httpx
    from dishka import AsyncContainer
    from fastapi import FastAPI

    from src.app.application.common.policies.access_policy import OperatorPrincipal
    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration


class Empty(CapabilityModel):
    pass


class Proposes(Capability[Empty, Empty]):
    name: ClassVar[str] = "propose_something"
    summary: ClassVar[str] = "a propose double"
    risk: ClassVar[RiskClass] = RiskClass.PROPOSE
    input_model: ClassVar[type[CapabilityModel]] = Empty
    output_model: ClassVar[type[CapabilityModel]] = Empty

    async def __call__(self, caller: OperatorPrincipal, request: Empty) -> Empty:
        return Empty()


class Acts(Proposes):
    name: ClassVar[str] = "act_on_something"
    risk: ClassVar[RiskClass] = RiskClass.ACT


class WritesThenRefuses(Proposes):
    name: ClassVar[str] = "writes_then_refuses"

    def __init__(self, operators: OperatorRepository) -> None:
        self._operators = operators

    async def __call__(self, caller: OperatorPrincipal, request: Empty) -> Empty:
        await self._operators.set_frozen(caller.workspace_id, True)
        raise OperatorRefusedError("out_of_scope", "refused after writing", bound="test")


class BreaksTheDatabase(Proposes):
    name: ClassVar[str] = "breaks_the_database"

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def __call__(self, caller: OperatorPrincipal, request: Empty) -> Empty:
        await self._session.execute(text("SELECT * FROM no_such_table"))
        return Empty()


DOUBLES: dict[str, Any] = {
    **CAPABILITIES,
    Proposes.name: Proposes,
    Acts.name: Acts,
    WritesThenRefuses.name: WritesThenRefuses,
    BreaksTheDatabase.name: BreaksTheDatabase,
}


class ScopedResolver(CapabilityResolver):
    def __init__(self, scope: AsyncContainer) -> None:
        self._scope = scope

    async def resolve[C](self, cls: type[C]) -> C:
        if cls is WritesThenRefuses:
            return WritesThenRefuses(await self._scope.get(OperatorRepository))  # type: ignore[return-value]
        if cls is BreaksTheDatabase:
            return BreaksTheDatabase(await self._scope.get(AsyncSession))  # type: ignore[return-value]
        if cls in (Proposes, Acts):
            return cls()
        return await self._scope.get(cls)


class DownLimiter(RateLimiter):
    async def consume(self, key: str, *, limit: int, window_seconds: int) -> RateLimitDecision:
        raise RateLimiterUnavailableError

    async def usage(self, key: str, *, window_seconds: int) -> int:
        raise RateLimiterUnavailableError


async def invoke(
    app: FastAPI,
    key: str,
    name: str,
    raw: object = None,
    *,
    limiter: RateLimiter | None = None,
    session_id: uuid.UUID | None = None,
    lease_token: uuid.UUID | None = None,
) -> CallResult:
    async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
        pipeline = InvokeCapability(
            await scope.get(OperatorRepository),
            await scope.get(OperatorEventLog),
            await scope.get(WorkspaceRepository),
            ScopedResolver(scope),
            limiter or await scope.get(RateLimiter),
            await scope.get(UnitOfWork),
            await scope.get(AssistantSessions),
            await scope.get(AgentRoute),
            DOUBLES,
        )
        return await pipeline.execute(
            key,
            name,
            {} if raw is None else raw,
            session_id=session_id,
            lease_token=lease_token or session_id,
        )


def code(result: CallResult) -> str | None:
    return None if result.error is None else result.error["code"]


async def create(
    client: httpx.AsyncClient, owner: dict[str, str], workspace: str, **body: Any
) -> dict[str, Any]:
    made = await client.post(
        f"{WORKSPACES}/{workspace}/operators",
        headers=owner,
        json={"name": f"agent-{secrets.token_hex(3)}", **body},
    )
    assert made.status_code == 201, made.text
    created: dict[str, Any] = made.json()
    return created


async def events(migrated_url: str, operator_id: str) -> list[tuple[object, ...]]:
    return await sql(
        migrated_url,
        "SELECT capability, outcome, code FROM operator_events "
        f"WHERE operator_id = '{operator_id}' ORDER BY created_at, id",
    )


async def test_a_key_is_shown_once_never_works_for_a_person_and_caps_hold_under_a_race(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    first = await create(client, owner, workspace, name="Planner")
    taken = await client.post(
        f"{WORKSPACES}/{workspace}/operators", headers=owner, json={"name": "PLANNER"}
    )
    person_path = await client.get(
        f"{WORKSPACES}/{workspace}/operators", headers=bearer(first["secret"])
    )
    stored = await sql(migrated_url, "SELECT hash, prefix FROM operator_keys")
    await asyncio.gather(*(create(client, owner, workspace) for _ in range(18)))
    racing = await asyncio.gather(
        *(
            client.post(
                f"{WORKSPACES}/{workspace}/operators",
                headers=owner,
                json={"name": f"late-{index}"},
            )
            for index in range(3)
        )
    )
    keys = [
        await client.post(f"/api/v1/operators/{first['operator']['id']}/keys", headers=owner)
        for _ in range(5)
    ]

    assert first["secret"].startswith("ssok_")
    assert first["secret"] not in str(stored)
    assert taken.json()["error"]["code"] == "operator_name_taken"
    assert person_path.status_code == 401
    assert sorted(answer.status_code for answer in racing) == [201, 409, 409]
    assert [answer.status_code for answer in keys] == [201, 201, 201, 201, 409]


async def test_the_order_of_refusals_and_a_revoked_key_writes_nothing(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    made = await create(client, owner, workspace)
    key, operator_id = made["secret"], made["operator"]["id"]

    await client.post(f"/api/v1/operators/{operator_id}/pause", headers=owner)
    paused = await invoke(app, key, "no_such_capability")
    await client.post(f"/api/v1/operators/{operator_id}/resume", headers=owner)
    await client.put(
        f"{WORKSPACES}/{workspace}/operators/frozen", headers=owner, json={"frozen": True}
    )
    frozen = await invoke(app, key, Acts.name)
    await client.put(
        f"{WORKSPACES}/{workspace}/operators/frozen", headers=owner, json={"frozen": False}
    )
    await client.delete(
        f"/api/v1/operators/{operator_id}/keys/{made['operator']['keys'][0]['id']}",
        headers=owner,
    )
    revoked = await invoke(app, key, "list_machines")

    assert code(paused) == "operator_paused"
    assert code(frozen) == "workspace_frozen"
    assert code(revoked) == "unauthenticated"
    assert await events(migrated_url, operator_id) == [
        ("no_such_capability", "refused", "operator_paused"),
        ("act_on_something", "refused", "workspace_frozen"),
    ]


async def test_pausing_refuses_the_very_next_call(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    made = await create(client, owner, workspace)

    before = await invoke(app, made["secret"], "list_machines")
    await client.post(f"/api/v1/operators/{made['operator']['id']}/pause", headers=owner)
    after = await invoke(app, made["secret"], "list_machines")

    assert before.ok
    assert code(after) == "operator_paused"


async def test_the_ceiling_is_ordered_and_the_allowlist_holds(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    reader = await create(client, owner, workspace)
    proposer = await create(client, owner, workspace, risk_ceiling="propose")
    listed = await create(client, owner, workspace, capabilities=["get_machine"])

    assert code(await invoke(app, reader["secret"], Proposes.name)) == "risk_exceeded"
    assert code(await invoke(app, proposer["secret"], Acts.name)) == "risk_exceeded"
    assert (await invoke(app, proposer["secret"], Proposes.name)).ok
    assert code(await invoke(app, listed["secret"], "list_machines")) == "not_allowed"


async def test_the_rate_limit_and_a_limiter_outage_split_reads_from_proposals(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    made = await create(
        client, owner, workspace, risk_ceiling="propose", limits={"calls_per_minute": 2}
    )
    key = made["secret"]

    calls = [await invoke(app, key, "list_machines") for _ in range(3)]
    read_while_down = await invoke(app, key, "list_machines", limiter=DownLimiter())
    propose_while_down = await invoke(app, key, Proposes.name, limiter=DownLimiter())

    assert [call.ok for call in calls] == [True, True, False]
    assert calls[2].error is not None
    assert calls[2].error["code"] == "rate_limited"
    assert calls[2].error["retry_after"] > 0
    assert read_while_down.ok
    assert code(propose_while_down) == "rate_limited"


async def test_a_refused_or_broken_capability_keeps_its_record_and_none_of_its_work(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    made = await create(client, owner, workspace, risk_ceiling="propose")

    refused = await invoke(app, made["secret"], WritesThenRefuses.name)
    broken = await invoke(app, made["secret"], BreaksTheDatabase.name)
    frozen = await sql(
        migrated_url,
        f"SELECT operators_frozen FROM workspace_policies WHERE workspace_id = '{workspace}'",
    )
    columns = await sql(
        migrated_url,
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'operator_events'",
    )

    assert code(refused) == "out_of_scope"
    assert code(broken) == "failed"
    assert broken.error is not None
    assert "no_such_table" not in broken.error["message"]
    assert frozen in ([], [(False,)])
    assert await events(migrated_url, made["operator"]["id"]) == [
        ("writes_then_refuses", "refused", "out_of_scope"),
        ("breaks_the_database", "failed", "failed"),
    ]
    assert {str(row[0]) for row in columns} == {
        "id",
        "created_at",
        "workspace_id",
        "operator_id",
        "key_id",
        "capability",
        "risk",
        "outcome",
        "code",
        "duration_ms",
        "session_id",
        "machine_ids",
    }


async def test_reads_stay_inside_the_selector_the_playbook_list_and_the_workspace(
    app: FastAPI, client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)
    other_workspace = await organization(client, owner)
    chosen, _ = await team_playbook(client, owner, workspace, private=True)
    moved, _ = await team_playbook(client, owner, workspace, private=True)
    token = await machine_token(client, owner, workspace)
    prod = await enrol(client, token["token"], "web-prod", "env=prod", "role=web")
    dev = await enrol(client, token["token"], "web-dev", "env=dev", "role=web")
    await enrol(client, token["token"], "web-staging", "env=staging", "role=web")
    elsewhere_token = await machine_token(client, owner, other_workspace)
    elsewhere = await enrol(client, elsewhere_token["token"], "far", "env=prod")
    made = await create(client, owner, workspace, selector="env=prod", playbook_ids=[chosen, moved])
    key = made["secret"]
    await client.post(
        f"/api/v1/playbooks/{moved}/move", headers=owner, json={"workspace_id": other_workspace}
    )

    listed = await invoke(app, key, "list_machines")
    narrowed = await invoke(app, key, "list_machines", {"selector": "role=web"})
    contradicted = await invoke(app, key, "list_machines", {"selector": "env=staging"})
    outside = await invoke(app, key, "get_machine", {"machine_id": dev["machine_id"]})
    foreign = await invoke(app, key, "get_machine", {"machine_id": elsewhere["machine_id"]})
    inside = await invoke(app, key, "get_machine", {"machine_id": prod["machine_id"]})
    playbooks = await invoke(app, key, "list_playbooks")
    gone = await invoke(app, key, "get_playbook", {"playbook_id": moved})
    steps = await invoke(app, key, "get_playbook", {"playbook_id": chosen})
    extra = await invoke(app, key, "list_machines", {"everything": True})

    def names(result: CallResult) -> list[str]:
        assert result.output is not None, result.error
        return [machine["name"] for machine in result.output["machines"]]

    assert names(listed) == ["web-prod"]
    assert names(narrowed) == ["web-prod"]
    assert names(contradicted) == []
    assert outside.error is not None
    assert (outside.error["code"], outside.error["bound"]) == ("out_of_scope", "selector env=prod")
    assert code(foreign) == "not_found"
    assert inside.output is not None
    assert inside.output["facts"]["hostname"] == "web-prod"
    assert playbooks.output is not None
    assert [entry["id"] for entry in playbooks.output["playbooks"]] == [chosen]
    assert code(gone) == "not_found"
    assert steps.output is not None
    assert steps.output["steps"][0]["payload"]["name"] == "nginx"
    assert code(extra) == "invalid_input"


async def test_freezing_a_workspace_without_a_policy_row_survives_a_policy_save(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, workspace = await team(client, mailbox)

    frozen = await client.put(
        f"{WORKSPACES}/{workspace}/operators/frozen", headers=owner, json={"frozen": True}
    )
    await set_policy(client, owner, workspace, [])
    listed = await client.get(f"{WORKSPACES}/{workspace}/operators", headers=owner)

    assert frozen.status_code == 204
    assert listed.json()["frozen"] is True


async def test_every_capability_resolves_from_the_real_container(app: FastAPI) -> None:
    async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
        resolver = await scope.get(CapabilityResolver)
        for cls in CAPABILITIES.values():
            assert isinstance(await resolver.resolve(cls), cls)


RUNTIME_ROLE = "operator_runtime"


async def as_runtime(migrated_url: str, statement: str) -> list[tuple[object, ...]]:
    owner_url = migrated_url
    scheme, _, rest = owner_url.partition("://")
    host = rest.partition("@")[2]
    engine = create_async_engine(f"{scheme}://{RUNTIME_ROLE}:runtime@{host}")
    try:
        async with engine.begin() as connection:
            result = await connection.execute(text(statement))
            return [tuple(row) for row in result.all()] if result.returns_rows else []
    finally:
        await engine.dispose()


@pytest.fixture
async def runtime_role(migrated_url: str) -> Callable[[str], Awaitable[list[tuple[object, ...]]]]:
    await sql(
        migrated_url,
        f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{RUNTIME_ROLE}') "
        f"THEN CREATE ROLE {RUNTIME_ROLE} LOGIN PASSWORD 'runtime'; END IF; END $$",
    )
    for statement in (
        "REVOKE ALL ON SCHEMA public FROM PUBLIC",
        f"GRANT USAGE ON SCHEMA public TO {RUNTIME_ROLE}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {RUNTIME_ROLE}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {RUNTIME_ROLE}",
        f"GRANT EXECUTE ON FUNCTION operator_events_maintain() TO {RUNTIME_ROLE}",
    ):
        await sql(migrated_url, statement)

    async def run(statement: str) -> list[tuple[object, ...]]:
        return await as_runtime(migrated_url, statement)

    return run


async def partitions(migrated_url: str) -> list[str]:
    rows = await sql(
        migrated_url,
        "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
        "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = 'operator_events' "
        "ORDER BY c.relname",
    )
    return [str(row[0]) for row in rows]


async def test_the_runtime_role_keeps_three_months_ahead_and_drops_last_years(
    app: FastAPI,
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    migrated_url: str,
    runtime_role: Callable[[str], Awaitable[list[tuple[object, ...]]]],
) -> None:
    current = await partitions(migrated_url)
    await sql(
        migrated_url,
        "CREATE TABLE IF NOT EXISTS operator_events_2020_01 PARTITION OF operator_events "
        "FOR VALUES FROM ('2020-01-01 00:00+00') TO ('2020-02-01 00:00+00')",
    )
    with pytest.raises(Exception, match="permission denied"):
        await runtime_role("CREATE TABLE sneaky (id int)")
    await runtime_role("SELECT operator_events_maintain()")
    once = await partitions(migrated_url)
    await runtime_role("SELECT operator_events_maintain()")
    twice = await partitions(migrated_url)
    month = str(current[0]).removeprefix("operator_events_").replace("_", "-")
    last = await sql(
        migrated_url,
        f"SELECT (date '{month}-01' + interval '1 month' - interval '1 second') AT TIME ZONE 'UTC'",
    )
    boundary = await sql(
        migrated_url,
        "WITH inserted AS (INSERT INTO operator_events (id, created_at, workspace_id, operator_id, "
        "key_id, capability, outcome, duration_ms) VALUES "
        f"(gen_random_uuid(), '{last[0][0]}', gen_random_uuid(), gen_random_uuid(), "
        "gen_random_uuid(), 'boundary', 'ok', 0), "
        f"(gen_random_uuid(), date '{month}-01' + interval '1 month', gen_random_uuid(), "
        "gen_random_uuid(), gen_random_uuid(), 'boundary', 'ok', 0) RETURNING tableoid) "
        "SELECT tableoid::regclass::text FROM inserted ORDER BY 1",
    )
    owner, workspace = await team(client, mailbox)
    made = await create(client, owner, workspace)
    current_partition = current[0]
    await sql(migrated_url, f"DROP TABLE {current_partition}")
    without = await invoke(app, made["secret"], "list_machines")
    nothing = await sql(
        migrated_url,
        f"SELECT count(*) FROM operator_events WHERE operator_id = '{made['operator']['id']}'",
    )
    await runtime_role("SELECT operator_events_maintain()")

    assert len(current) == 3
    assert once == current
    assert twice == current
    assert [str(row[0]) for row in boundary] == current[:2]
    assert code(without) == "failed"
    assert nothing == [(0,)]
