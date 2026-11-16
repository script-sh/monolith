from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy import Connection, Engine

pytestmark = pytest.mark.integration

GRANTS = Path(__file__).resolve().parents[2] / "docker" / "postgres-init" / "assistant-grants.sql"
PROCESS = "assistant_proc_probe"
RUNTIME = "assistant_app_probe"
OUTSIDER = "assistant_outsider_probe"


def allowed(connection: Connection, query: str, role: str, *arguments: str) -> bool:
    binds = ", ".join(f"'{argument}'" for argument in arguments)
    return bool(connection.execute(text(f"SELECT {query}('{role}', {binds})")).scalar())


def apply_grants(connection: Connection) -> None:
    connection.execute(text(f"SELECT set_config('assistant.app_role', '{RUNTIME}', false)"))
    connection.execute(text(f"SELECT set_config('assistant.role', '{PROCESS}', false)"))
    connection.exec_driver_sql(GRANTS.read_text())


def test_the_grants_file_leaves_the_process_unable_to_make_raise_or_clear_what_bounds_it(
    engine: Engine,
) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        for role in (PROCESS, RUNTIME, OUTSIDER):
            connection.execute(text(f"CREATE ROLE {role}"))

        apply_grants(connection)
        apply_grants(connection)

        table = "has_table_privilege"
        column = "has_column_privilege"
        sessions = "assistant.sessions"
        process = [
            allowed(connection, table, PROCESS, sessions, "SELECT"),
            allowed(connection, table, PROCESS, sessions, "DELETE"),
            allowed(connection, column, PROCESS, sessions, "last_seq", "UPDATE"),
            allowed(connection, column, PROCESS, sessions, "last_activity_at", "UPDATE"),
        ]
        refused = [
            allowed(connection, table, PROCESS, sessions, "INSERT"),
            allowed(connection, table, PROCESS, "assistant.operator_keys", "INSERT"),
            allowed(connection, table, PROCESS, "assistant.operator_keys", "UPDATE"),
            allowed(connection, table, PROCESS, "assistant.operator_keys", "DELETE"),
            *(
                allowed(connection, column, PROCESS, sessions, name, "UPDATE")
                for name in (
                    "state",
                    "pause_reason",
                    "paused_at_seq",
                    "stop_requested_at",
                    "user_id",
                    "workspace_id",
                    "operator_id",
                    "title",
                    "deleted_at",
                    "allotment_usd",
                    "allotment_tokens",
                    "spent_usd",
                    "spent_input_tokens",
                    "spent_output_tokens",
                    "grant_usd",
                )
            ),
            allowed(connection, table, OUTSIDER, sessions, "SELECT"),
            allowed(connection, "has_schema_privilege", OUTSIDER, "assistant", "USAGE"),
            allowed(
                connection,
                "has_function_privilege",
                OUTSIDER,
                "assistant.pause(uuid, text)",
                "EXECUTE",
            ),
            allowed(
                connection,
                "has_function_privilege",
                RUNTIME,
                "assistant.pause(uuid, text)",
                "EXECUTE",
            ),
        ]
        runtime = [
            allowed(connection, table, RUNTIME, sessions, "INSERT"),
            allowed(connection, table, RUNTIME, sessions, "UPDATE"),
            allowed(connection, table, RUNTIME, "assistant.operator_keys", "INSERT"),
            allowed(
                connection,
                "has_function_privilege",
                RUNTIME,
                "assistant.continue_paused(uuid)",
                "EXECUTE",
            ),
        ]
        functions = [
            allowed(
                connection,
                "has_function_privilege",
                PROCESS,
                "assistant.pause(uuid, text)",
                "EXECUTE",
            ),
            allowed(
                connection,
                "has_function_privilege",
                PROCESS,
                "assistant.continue_paused(uuid)",
                "EXECUTE",
            ),
        ]
        transaction.rollback()

    assert process == [True] * 4
    assert refused == [False] * len(refused)
    assert runtime == [True] * 4
    assert functions == [True, True]


def test_a_pause_records_where_it_stopped_and_a_continue_needs_a_newer_person_message(
    engine: Engine,
) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        session = uuid4()
        connection.execute(
            text(
                "INSERT INTO assistant.sessions (id, workspace_id, user_id, operator_id, title, "
                "state, last_seq, spent_usd, spent_input_tokens, spent_output_tokens, "
                "allotment_usd, allotment_tokens, grant_usd, grant_tokens) "
                "SELECT :id, w.id, w.personal_owner_id, gen_random_uuid(), 't', 'active', 5, "
                "0.9, 100, 50, 1, 500000, 1, 500000 FROM workspaces w "
                "JOIN users u ON u.id = w.personal_owner_id WHERE u.username = 'ghost'"
            ),
            {"id": session},
        )

        def pause() -> bool:
            return bool(
                connection.execute(
                    text("SELECT assistant.pause(:id, 'session_cap')"), {"id": session}
                ).scalar()
            )

        def resume() -> bool:
            return bool(
                connection.execute(
                    text("SELECT assistant.continue_paused(:id)"), {"id": session}
                ).scalar()
            )

        def say(seq: int, role: str) -> None:
            connection.execute(
                text(
                    "INSERT INTO assistant.messages (session_id, seq, workspace_id, role, kind, "
                    "body) SELECT :id, :seq, workspace_id, :role, 'text', '{}'::jsonb "
                    "FROM assistant.sessions WHERE id = :id"
                ),
                {"id": session, "seq": seq, "role": role},
            )

        def row() -> tuple[object, ...]:
            return tuple(
                connection.execute(
                    text(
                        "SELECT state, pause_reason, paused_at_seq, allotment_usd, "
                        "allotment_tokens FROM assistant.sessions WHERE id = :id"
                    ),
                    {"id": session},
                ).one()
            )

        before = resume()
        first = pause()
        paused = row()
        second = pause()
        say(7, "assistant")
        say(5, "person")
        no_newer = resume()
        say(6, "person")
        newer = resume()
        resumed = row()
        transaction.rollback()

    assert (before, first, second, no_newer, newer) == (False, True, False, False, True)
    assert paused[:3] == ("paused", "session_cap", 5)
    assert resumed[0] == "active"
    assert resumed[1:3] == (None, None)
    assert float(str(resumed[3])) == pytest.approx(0.9 + 1)
    assert resumed[4] == 150 + 500000
