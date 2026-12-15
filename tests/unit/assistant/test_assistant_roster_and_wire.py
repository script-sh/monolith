from __future__ import annotations

import uuid
from typing import Any, get_args

import pytest
from pydantic import BaseModel

from src.app.application.capabilities import CAPABILITIES
from src.app.application.capabilities.assistant import Agent
from src.app.application.common.ports.event_bus import Signal
from src.app.assistant import destinations as process_destinations
from src.app.assistant import keys, signals
from src.app.assistant.ids import typed_ids
from src.app.assistant.links import clean_text
from src.app.assistant.roster import MAX_CAPABILITIES, ROSTER, names
from src.app.domain.assistant import destinations as domain_destinations
from src.app.infrastructure.messaging.redis_event_bus import channel
from src.app.infrastructure.security.assistant_sealer import AesAssistantSealer


def test_every_capability_is_in_an_entry_and_every_entry_names_a_capability() -> None:
    named = {name for entry in ROSTER for name in entry.capabilities}

    assert named == set(CAPABILITIES)
    assert all(len(entry.capabilities) <= MAX_CAPABILITIES for entry in ROSTER)
    assert all(len(name) <= 20 for name in names(ROSTER))


def test_the_gateway_accepts_every_specialist_of_the_roster() -> None:
    assert {"supervisor", *names(ROSTER)} == set(get_args(Agent))


def test_the_navigation_table_equals_the_one_the_api_validates_context_against() -> None:
    process = {
        destination: {name: (p.kind, p.required, p.choices) for name, p in params.items()}
        for destination, params in process_destinations.DESTINATIONS.items()
    }
    domain = {
        destination: {
            name: ("text" if p.kind == "text" else p.kind, p.required, p.choices)
            for name, p in params.items()
        }
        for destination, params in domain_destinations.DESTINATIONS.items()
    }

    assert process == domain


def test_the_signal_channels_are_the_ones_the_event_bus_publishes() -> None:
    session = uuid.uuid4()

    assert channel(Signal.ASSISTANT) == signals.WAKEUP_CHANNEL
    assert signals.session_channel(session) == channel(Signal.ASSISTANT_SESSION, str(session))


def test_a_key_sealed_by_the_api_opens_in_the_process_and_only_for_its_operator() -> None:
    key = "ab" * 32
    operator = uuid.uuid4()
    sealed = AesAssistantSealer(key).seal(operator, "ssok_secret")

    assert keys.unseal(key, operator, sealed) == "ssok_secret"
    with pytest.raises(keys.UnsealError):
        keys.unseal(key, uuid.uuid4(), sealed)
    with pytest.raises(keys.UnsealError):
        keys.unseal("cd" * 32, operator, sealed)


class Inner(BaseModel):
    id: uuid.UUID
    title: str


class Output(BaseModel):
    items: list[Inner]
    note: str | None = None
    job_ids: list[uuid.UUID] = []
    owner_id: uuid.UUID | None = None


def test_only_ids_at_positions_the_output_schema_types_as_uuid_are_seen() -> None:
    schema = Output.model_json_schema()
    first, second, third, fourth = (str(uuid.uuid4()) for _ in range(4))
    value: dict[str, Any] = {
        "items": [{"id": first, "title": f"look at {second}"}],
        "note": third,
        "job_ids": [fourth],
        "owner_id": None,
    }

    assert typed_ids(value, schema) == {first, fourth}


def test_links_are_removed_unless_they_are_a_page_of_the_product() -> None:
    page = uuid.uuid4()

    assert clean_text("open [it](/fleet/" + str(page) + ") now") == f"open [it](/fleet/{page}) now"
    assert clean_text("[x](https://evil.example)") == "[link removed]"
    assert clean_text("[x](/api/v1/auth/logout)") == "[link removed]"
    assert clean_text("[x](//evil.example/a)") == "[link removed]"
    assert clean_text("go to www.evil.example today") == "go to [link removed] today"
    assert clean_text("ftp://evil.example/a") == "[link removed]"
    assert "javascript" not in clean_text("[x](javascript:alert(1))")
