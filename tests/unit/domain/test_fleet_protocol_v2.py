"""Protocol v2 (`MACHINE_INSIGHT_PLAN` 2.0-2.1): the silence rule and facts that must not rehash."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from src.app.domain.fleet.facts import Facts, canonical_bytes, dumped, stable_part
from src.app.domain.fleet.machine import Machine
from src.app.domain.workspaces.value_objects import WorkspaceId

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def machine(seen_ago: timedelta, heartbeat_seconds: int | None) -> Machine:
    return Machine(
        workspace_id=WorkspaceId(uuid4()),
        name="web-1",
        labels={},
        credential_hash="0" * 64,
        credential_prefix="ssmc_",
        token_id=1,
        enrolled_at=NOW - timedelta(days=1),
        last_seen_at=NOW - seen_ago,
        heartbeat_seconds=heartbeat_seconds,
    )


def document(**overrides: Any) -> dict[str, Any]:
    return {
        "schema": 1,
        "hostname": "web-1",
        "os": {"id": "debian", "version_id": "12"},
        "services": [{"name": "nginx", "active": True, "enabled": True}],
        "collected_at": "2026-12-14T12:00:00Z",
        **overrides,
    }


def test_silent_means_three_missed_beats_not_the_old_fixed_window() -> None:
    assert machine(timedelta(seconds=89), 30).online(NOW)
    assert not machine(timedelta(seconds=91), 30).online(NOW)


def test_an_agent_that_never_said_its_cadence_keeps_the_fifteen_minute_window() -> None:
    assert machine(timedelta(minutes=14), None).online(NOW)
    assert not machine(timedelta(minutes=16), None).online(NOW)


def test_a_schema_1_document_hashes_exactly_as_before_the_new_sections_existed() -> None:
    legacy = {
        "schema": 1,
        "hostname": "web-1",
        "os": {"id": "debian", "version_id": "12", "pretty_name": ""},
        "kernel": "",
        "arch": "",
        "cpus": 0,
        "memory_mb": 0,
        "packages": None,
        "services": [{"name": "nginx", "active": True, "enabled": True}],
    }
    current = stable_part(dumped(Facts.model_validate(document())))

    assert (
        hashlib.sha256(canonical_bytes(current)).digest()
        == hashlib.sha256(canonical_bytes(legacy)).digest()
    )


def test_schema_2_carries_its_sections_and_a_listening_socket_has_no_pid() -> None:
    sent = document(
        schema=2,
        services=[{"name": "nginx", "active": True, "enabled": True, "failed": False}],
        listening=[{"proto": "tcp", "address": "0.0.0.0", "port": 22, "public": True}],
        users=[{"name": "root", "uid": 0, "sudo": True}],
    )

    assert dumped(Facts.model_validate(sent))["listening"][0]["process"] == ""
    with pytest.raises(ValidationError):
        Facts.model_validate(
            document(
                schema=2,
                listening=[{"proto": "tcp", "address": "::", "port": 22, "public": True, "pid": 7}],
            )
        )


def test_schema_3_is_refused() -> None:
    with pytest.raises(ValidationError):
        Facts.model_validate(document(schema=3))
