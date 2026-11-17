from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import psycopg
import pytest
from psycopg import errors
from psycopg.rows import dict_row
from sqlalchemy import create_engine, text

from src.app.assistant.app import CHECKPOINT_TABLES, open_pool
from tests.assistant_process_doubles import (
    GRANTS,
    PROCESS_ROLE,
    process_settings_for,
    provision_role,
    role_dsn,
)
from tests.conftest import alembic_config
from tests.e2e.test_access_tokens import sql
from tests.e2e.test_assistant_chats import start
from tests.e2e.test_fleet import team

if TYPE_CHECKING:
    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration
pytest_plugins = ["tests.assistant_process_doubles"]


def as_role(url: str) -> psycopg.Connection[dict[str, object]]:
    return psycopg.connect(role_dsn(url), autocommit=True, row_factory=dict_row)


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT 1 FROM public.machines",
        "SELECT 1 FROM public.users",
        "UPDATE public.ai_usage SET cost_usd = 0",
        "INSERT INTO assistant.sessions (id) VALUES (gen_random_uuid())",
        "UPDATE assistant.sessions SET allotment_usd = 1000",
        "UPDATE assistant.sessions SET allotment_tokens = 1000",
        "UPDATE assistant.sessions SET spent_usd = 0",
        "UPDATE assistant.sessions SET spent_input_tokens = 0",
        "UPDATE assistant.sessions SET user_id = 1",
        "UPDATE assistant.sessions SET stop_requested_at = NULL",
        "UPDATE assistant.sessions SET state = 'active'",
        "UPDATE assistant.sessions SET deleted_at = NULL",
        "UPDATE assistant.sessions SET title = 'x'",
        "INSERT INTO assistant.wakeups (id, session_id, workspace_id, user_id, state) "
        "VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 1, 'queued')",
        "UPDATE assistant.operator_keys SET sealed = '\\x00'",
        "DELETE FROM assistant.operator_keys",
        "INSERT INTO assistant.operator_keys (workspace_id, operator_id, sealed) "
        "VALUES (gen_random_uuid(), gen_random_uuid(), '\\x00')",
    ],
)
async def test_the_process_role_cannot_reach_what_only_the_api_or_the_person_may(
    process_url: str, statement: str
) -> None:
    with as_role(process_url) as connection, pytest.raises(errors.InsufficientPrivilege):
        connection.execute(statement)


async def test_the_process_role_cannot_write_a_message_as_the_person_but_can_as_itself(
    client: httpx.AsyncClient, mailbox: Mailbox, process_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    chat = await start(client, owner, workspace)
    insert = (
        "INSERT INTO assistant.messages (session_id, seq, workspace_id, role, kind, body) "
        "VALUES (%s, %s, %s, %s, 'text', '{}')"
    )

    with as_role(process_url) as connection:
        with pytest.raises(errors.InsufficientPrivilege):
            connection.execute(insert, (chat, 50, workspace, "person"))
        connection.execute(insert, (chat, 51, workspace, "assistant"))
        bumped = connection.execute(
            "UPDATE assistant.sessions SET last_seq = last_seq + 1 WHERE id = %s",
            (chat,),
        )

    assert bumped.rowcount == 1


async def test_continue_paused_changes_nothing_without_a_newer_person_message(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, process_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    chat = await start(client, owner, workspace)
    await sql(
        migrated_url,
        "UPDATE assistant.sessions SET state = 'paused', pause_reason = 'session_cap', "
        f"paused_at_seq = last_seq WHERE id = '{chat}'",
    )

    with as_role(process_url) as connection:
        refused = connection.execute(
            "SELECT assistant.continue_paused(%s) AS resumed",
            (chat,),
        ).fetchone()
        state = await sql(migrated_url, f"SELECT state FROM assistant.sessions WHERE id = '{chat}'")
        await sql(
            migrated_url,
            "UPDATE assistant.sessions SET last_seq = last_seq + 1 "
            f"WHERE id = '{chat}'; INSERT INTO assistant.messages "
            "(session_id, seq, workspace_id, role, kind, body) "
            f"SELECT id, last_seq, workspace_id, 'person', 'text', '{{}}' "
            f"FROM assistant.sessions WHERE id = '{chat}'",
        )
        allowed = connection.execute(
            "SELECT assistant.continue_paused(%s) AS resumed",
            (chat,),
        ).fetchone()

    assert refused == {"resumed": False}
    assert state == [("paused",)]
    assert allowed == {"resumed": True}


async def test_pausing_through_the_definer_function_is_a_no_op_on_a_paused_chat(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str, process_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    chat = await start(client, owner, workspace)

    with as_role(process_url) as connection:
        first = connection.execute(
            "SELECT assistant.pause(%s, 'session_cap') AS paused",
            (chat,),
        ).fetchone()
        second = connection.execute(
            "SELECT assistant.pause(%s, 'hops') AS paused",
            (chat,),
        ).fetchone()

    reason = await sql(
        migrated_url, f"SELECT pause_reason FROM assistant.sessions WHERE id = '{chat}'"
    )
    assert (first, second) == ({"paused": True}, {"paused": False})
    assert reason == [("session_cap",)]


async def test_the_checkpointer_writes_and_resumes_a_thread_connected_as_the_process_role(
    process_url: str,
) -> None:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Command, interrupt
    from typing_extensions import TypedDict

    class Memory(TypedDict, total=False):
        value: str

    async def ask(_: Memory) -> Memory:
        return {"value": str(interrupt("question"))}

    graph: Any = StateGraph(Memory)
    graph.add_node("ask", ask)
    graph.add_edge(START, "ask")
    graph.add_edge("ask", END)
    thread = str(uuid.uuid4())
    config: Any = {"configurable": {"thread_id": thread}}
    async with open_pool(process_settings_for(process_url)) as pool:
        saver = AsyncPostgresSaver(pool)
        compiled = graph.compile(checkpointer=saver)
        paused = await compiled.ainvoke({}, config)
        resumed = await compiled.ainvoke(Command(resume="answer"), config)
        await saver.aprune([thread], strategy="keep_latest")
        await saver.adelete_thread(thread)

    assert paused["__interrupt__"][0].value == "question"
    assert resumed == {"value": "answer"}


async def test_the_checkpoint_grant_list_is_exactly_the_checkpoint_tables_of_the_catalog(
    process_url: str,
) -> None:
    tables = await sql(
        process_url,
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'assistant' "
        "AND table_name LIKE 'checkpoint%' AND table_name <> 'checkpoint_migrations'",
    )

    assert {row[0] for row in tables} == set(CHECKPOINT_TABLES)


PRIVILEGES = (
    "SELECT 'table', table_name, privilege_type FROM information_schema.role_table_grants "
    "WHERE grantee = '{role}' AND table_schema = 'assistant' AND table_name NOT LIKE 'checkpoint%' "
    "UNION ALL SELECT 'column', table_name || '.' || column_name, privilege_type "
    "FROM information_schema.column_privileges WHERE grantee = '{role}' "
    "AND table_schema = 'assistant' AND table_name NOT LIKE 'checkpoint%' "
    "AND table_name NOT LIKE 'messages_%' "
    "UNION ALL SELECT 'routine', routine_name, privilege_type "
    "FROM information_schema.routine_privileges WHERE grantee = '{role}' "
    "AND routine_schema = 'assistant' "
    "UNION ALL SELECT 'policy', tablename || '.' || policyname, cmd FROM pg_policies "
    "WHERE schemaname = 'assistant' AND '{role}' = ANY(roles) ORDER BY 1, 2, 3"
)


def rows(url: str, statement: str) -> list[tuple[object, ...]]:
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return [tuple(row) for row in connection.execute(text(statement))]
    finally:
        engine.dispose()


def test_a_role_created_after_the_migrations_ends_with_the_privileges_of_the_migration_path(
    process_url: str,
) -> None:
    from alembic import command

    admin = create_engine(process_url, isolation_level="AUTOCOMMIT")
    fresh = f"parity_{uuid.uuid4().hex[:8]}"
    try:
        with admin.connect() as connection:
            connection.exec_driver_sql(f"CREATE DATABASE {fresh}")
        parity_url = process_url.rsplit("/", 1)[0] + "/" + fresh
        command.upgrade(alembic_config(parity_url), "head")
        later = rows(process_url, PRIVILEGES.format(role=PROCESS_ROLE))
        migration_path = rows(parity_url, PRIVILEGES.format(role=PROCESS_ROLE))
        provision_role(parity_url)
        after_script = rows(parity_url, PRIVILEGES.format(role=PROCESS_ROLE))
    finally:
        with admin.connect() as connection:
            connection.exec_driver_sql(f"DROP DATABASE IF EXISTS {fresh} WITH (FORCE)")
        admin.dispose()

    assert later
    assert migration_path == later
    assert after_script == later
    assert GRANTS.exists()


async def test_the_grants_file_does_nothing_where_the_schema_does_not_exist_yet(
    postgres_url: str,
) -> None:
    admin = create_engine(postgres_url, isolation_level="AUTOCOMMIT")
    empty = f"empty_{uuid.uuid4().hex[:8]}"
    try:
        with admin.connect() as connection:
            connection.exec_driver_sql(f"CREATE DATABASE {empty}")
        empty_url = postgres_url.rsplit("/", 1)[0] + "/" + empty
        engine = create_engine(empty_url, isolation_level="AUTOCOMMIT")
        with engine.connect() as connection:
            connection.execute(text(GRANTS.read_text().replace(":", "\\:")))
        engine.dispose()
    finally:
        with admin.connect() as connection:
            connection.exec_driver_sql(f"DROP DATABASE IF EXISTS {empty} WITH (FORCE)")
        admin.dispose()
