from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_assistant_schema import PROCESS, RUNTIME, allowed, apply_grants

if TYPE_CHECKING:
    from sqlalchemy import Connection, Engine

pytestmark = pytest.mark.integration


def seeded_chat(connection: Connection) -> tuple[object, object]:
    session = uuid4()
    workspace = connection.execute(
        text(
            "INSERT INTO assistant.sessions (id, workspace_id, user_id, operator_id, title, state, "
            "allotment_usd, allotment_tokens, grant_usd, grant_tokens) "
            "SELECT :id, w.id, w.personal_owner_id, gen_random_uuid(), 't', 'active', 1, 1, 1, 1 "
            "FROM workspaces w JOIN users u ON u.id = w.personal_owner_id "
            "WHERE u.username = 'ghost' RETURNING workspace_id"
        ),
        {"id": session},
    ).scalar_one()
    return session, workspace


def write(connection: Connection, role: str, session: object, workspace: object, who: str) -> bool:
    connection.execute(text(f"SET LOCAL ROLE {role}"))
    savepoint = connection.begin_nested()
    try:
        connection.execute(
            text(
                "INSERT INTO assistant.messages (session_id, seq, workspace_id, role, kind, body) "
                "VALUES (:s, :seq, :w, :role, 'text', '{}'::jsonb)"
            ),
            {"s": session, "seq": 1 if who == "person" else 2, "w": workspace, "role": who},
        )
    except DBAPIError:
        savepoint.rollback()
        return False
    finally:
        connection.execute(text("RESET ROLE"))
    savepoint.commit()
    return True


def test_the_process_cannot_write_a_message_as_the_person_and_the_api_can(engine: Engine) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        for role in (PROCESS, RUNTIME):
            connection.execute(text(f"CREATE ROLE {role}"))
        apply_grants(connection)
        apply_grants(connection)
        session, workspace = seeded_chat(connection)

        as_process_person = write(connection, PROCESS, session, workspace, "person")
        as_process_assistant = write(connection, PROCESS, session, workspace, "assistant")
        as_api_person = write(connection, RUNTIME, session, workspace, "person")
        connection.execute(text(f"SET LOCAL ROLE {PROCESS}"))
        seen_by_process = connection.execute(
            text("SELECT count(*) FROM assistant.messages")
        ).scalar_one()
        connection.execute(text("RESET ROLE"))
        transaction.rollback()

    assert (as_process_person, as_process_assistant, as_api_person) == (False, True, True)
    assert seen_by_process == 2


def test_the_process_enqueues_nothing_and_cannot_touch_what_a_wakeup_is(engine: Engine) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        for role in (PROCESS, RUNTIME):
            connection.execute(text(f"CREATE ROLE {role}"))
        apply_grants(connection)
        table, column = "has_table_privilege", "has_column_privilege"
        wakeups = "assistant.wakeups"
        refused = [
            allowed(connection, table, PROCESS, wakeups, "INSERT"),
            allowed(connection, table, PROCESS, wakeups, "DELETE"),
            allowed(connection, table, PROCESS, "assistant.messages", "UPDATE"),
            allowed(connection, column, PROCESS, wakeups, "session_id", "UPDATE"),
            allowed(connection, column, PROCESS, wakeups, "user_id", "UPDATE"),
            allowed(connection, table, RUNTIME, "assistant.messages", "UPDATE"),
        ]
        granted = [
            allowed(connection, table, PROCESS, wakeups, "SELECT"),
            allowed(connection, column, PROCESS, wakeups, "lease_token", "UPDATE"),
            allowed(connection, column, PROCESS, wakeups, "state", "UPDATE"),
            allowed(connection, table, PROCESS, "assistant.messages", "INSERT"),
            allowed(connection, table, RUNTIME, wakeups, "INSERT"),
            allowed(connection, table, RUNTIME, "assistant.messages", "INSERT"),
            allowed(
                connection,
                "has_function_privilege",
                PROCESS,
                "assistant.messages_maintain()",
                "EXECUTE",
            ),
        ]
        transaction.rollback()

    assert refused == [False] * len(refused)
    assert granted == [True] * len(granted)


def test_maintenance_keeps_three_months_ahead_and_drops_only_what_is_past_retention(
    engine: Engine,
) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(
            text(
                "CREATE TABLE assistant.messages_2020_01 PARTITION OF assistant.messages "
                "FOR VALUES FROM ('2020-01-01 00:00+00') TO ('2020-02-01 00:00+00')"
            )
        )
        connection.execute(text("SELECT assistant.messages_maintain()"))
        names = {
            row[0]
            for row in connection.execute(
                text(
                    "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                    "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = 'messages'"
                )
            )
        }
        transaction.rollback()

    assert "messages_2020_01" not in names
    assert len(names) == 3
