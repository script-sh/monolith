from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import create_engine

from src.app.assistant.app import setup
from src.app.assistant.gateway import Answer, GatewayRefusedError
from src.app.assistant.roster import ROSTER
from src.app.assistant.settings import AssistantProcessSettings
from src.app.assistant.store import ChatGoneError, ChatRow, Lease
from src.app.assistant.tools import ToolResult, ToolSpec
from src.app.assistant.turn import Turn
from tests.conftest import TEST_ASSISTANT_KEY

if TYPE_CHECKING:
    from src.app.assistant.roster import Roster

SESSION = uuid.UUID("11111111-1111-4111-8111-111111111111")
WORKSPACE = uuid.UUID("22222222-2222-4222-8222-222222222222")
UUID_SCHEMA: dict[str, Any] = {"type": "string", "format": "uuid"}
KEY = "ssok_" + "k" * 43

LIST_OUTPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": UUID_SCHEMA, "title": {"type": "string"}},
            },
        }
    },
}


def settings(**overrides: Any) -> AssistantProcessSettings:
    return AssistantProcessSettings(_env_file=None, **overrides)


def call(name: str, arguments: dict[str, Any], identifier: str = "call_1") -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": identifier,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ],
    }


def calls(*pairs: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": f"call_{index}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
            for index, (name, arguments) in enumerate(pairs)
        ],
    }


def said(text: str) -> dict[str, Any]:
    return {"role": "assistant", "content": text}


def route(agent: str, task: str = "do it") -> dict[str, Any]:
    return call("route", {"agent": agent, "task": task})


def reply(text: str = "") -> dict[str, Any]:
    return call("reply", {"text": text})


@dataclass
class Request:
    agent: str
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    tool_choice: str

    @property
    def tool_names(self) -> list[str]:
        return [tool["function"]["name"] for tool in self.tools]


Script = Callable[[Request], dict[str, Any] | GatewayRefusedError]


class ScriptedGateway:
    def __init__(self, script: Script) -> None:
        self.script = script
        self.requests: list[Request] = []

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
        assert key == KEY
        request = Request(agent, messages, tools, tool_choice)
        self.requests.append(request)
        outcome = self.script(request)
        if isinstance(outcome, GatewayRefusedError):
            raise outcome
        return Answer(outcome, 10, 5)


class FakeStore:
    def __init__(self) -> None:
        self.parts: list[tuple[str | None, str, dict[str, Any]]] = []
        self.stop = False
        self.gone = False

    async def chat(self, session_id: uuid.UUID) -> ChatRow | None:
        if self.gone:
            return None
        return ChatRow(session_id, WORKSPACE, 1, uuid.uuid4(), "active", self.stop, False, 1)

    async def write_part(
        self,
        lease: Lease,
        turn_id: uuid.UUID,
        agent: str | None,
        kind: str,
        body: dict[str, Any],
        answers_seq: int | None = None,
    ) -> int:
        if self.gone:
            raise ChatGoneError
        self.parts.append((agent, kind, body))
        return len(self.parts)

    def kinds(self) -> list[str]:
        return [kind for _, kind, _ in self.parts]

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [body for _, k, body in self.parts if k == kind]


class FakeSignals:
    async def announce(self, session_id: uuid.UUID) -> None:
        return None


@dataclass
class ScriptedTools:
    specs: list[ToolSpec]
    results: dict[str, Callable[[dict[str, Any]], ToolResult]] = field(default_factory=dict)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def listing(self) -> list[ToolSpec]:
        return self.specs

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        self.calls.append((name, arguments))
        handler = self.results.get(name)
        return ToolResult(True, {}) if handler is None else handler(arguments)


def spec(name: str, output: dict[str, Any] | None = None) -> ToolSpec:
    return ToolSpec(
        name, f"{name} tool", {"type": "object", "properties": {}}, output or LIST_OUTPUT
    )


def make_turn(
    gateway: ScriptedGateway,
    tools: ScriptedTools,
    store: FakeStore,
    roster: Roster = ROSTER,
    **overrides: Any,
) -> Turn:
    lease = Lease(uuid.uuid4(), uuid.uuid4(), SESSION, WORKSPACE, 1)
    return Turn(
        settings=settings(**overrides),
        store=store,  # type: ignore[arg-type]
        lease=lease,
        turn_id=uuid.uuid4(),
        gateway=gateway,  # type: ignore[arg-type]
        tools=tools,
        specs={item.name: item for item in tools.specs},
        signals=FakeSignals(),  # type: ignore[arg-type]
        roster=roster,
        key=KEY,
        retry_delays=(0.0, 0.0, 0.0),
    )


def first_input(text: str = "hello") -> dict[str, Any]:
    return {
        "conversation": [{"id": "person-1", "role": "user", "content": text, "seq": 1}],
        "scratch": [],
        "route": None,
        "hops": 0,
        "tool_calls": 0,
        "consumed_seq": 1,
    }


PROCESS_ROLE = "monolith_assistant"
PROCESS_PASSWORD = "process-role-pw"
GRANTS = Path(__file__).resolve().parents[1] / "docker" / "postgres-init" / "assistant-grants.sql"


def process_settings_for(url: str, **overrides: Any) -> AssistantProcessSettings:
    _, _, rest = url.partition("://")
    credentials, _, host_and_db = rest.partition("@")
    owner, _, owner_password = credentials.partition(":")
    host_port, _, database = host_and_db.partition("/")
    host, _, port = host_port.partition(":")
    return AssistantProcessSettings(
        _env_file=None,
        POSTGRES_HOST=host,
        POSTGRES_PORT=int(port),
        POSTGRES_DB=database,
        POSTGRES_SSLMODE="disable",
        ASSISTANT_DATABASE_USER=PROCESS_ROLE,
        ASSISTANT_DATABASE_PASSWORD=PROCESS_PASSWORD,
        POSTGRES_MIGRATOR_USER=owner,
        POSTGRES_MIGRATOR_PASSWORD=owner_password,
        ASSISTANT_KEY=TEST_ASSISTANT_KEY,
        ASSISTANT_POLL_SECONDS=0.2,
        **overrides,
    )


def apply_grants(url: str) -> None:
    engine = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql(GRANTS.read_text())
    finally:
        engine.dispose()


def provision_role(url: str) -> None:
    engine = create_engine(url, isolation_level="AUTOCOMMIT")
    database = url.rsplit("/", 1)[1]
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql(
                "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = "
                f"'{PROCESS_ROLE}') THEN CREATE ROLE {PROCESS_ROLE} LOGIN PASSWORD "
                f"'{PROCESS_PASSWORD}'; END IF; END $$"
            )
            connection.exec_driver_sql(f"ALTER ROLE {PROCESS_ROLE} SET search_path = assistant")
            connection.exec_driver_sql(f"GRANT CONNECT ON DATABASE {database} TO {PROCESS_ROLE}")
            connection.exec_driver_sql("REVOKE ALL ON SCHEMA public FROM PUBLIC")
    finally:
        engine.dispose()
    asyncio.run(setup(process_settings_for(url)))
    apply_grants(url)


def role_dsn(url: str) -> str:
    settings = process_settings_for(url)
    return settings.conninfo()


@pytest.fixture(scope="session")
def process_url(migrated_url: str) -> str:
    provision_role(migrated_url)
    return migrated_url
