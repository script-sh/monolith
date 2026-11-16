from __future__ import annotations

import pytest

from src.app.domain.assistant.chat import ELLIPSIS, TITLE_WORDS_LIMIT, title_from
from src.app.domain.assistant.destinations import validated_context
from src.app.domain.assistant.errors import InvalidContextError

PLAYBOOK = "0197c9f0-2f3a-7b1c-9d4e-5a6b7c8d9e0f"


def test_a_title_is_cut_on_a_word_boundary_and_marked() -> None:
    message = "please install and harden nginx on every ubuntu machine of the staging fleet today"

    title = title_from(message)

    assert (
        title
        == "please install and harden nginx on every ubuntu machine of the staging fleet" + ELLIPSIS
    )
    assert len(title) <= TITLE_WORDS_LIMIT + 1
    assert message.startswith(title.removesuffix(ELLIPSIS))


def test_a_message_that_fits_keeps_its_words_with_whitespace_collapsed() -> None:
    assert title_from("  restart \n\n  nginx\t now ") == "restart nginx now"


def test_a_cut_that_lands_exactly_on_a_space_does_not_drop_a_word() -> None:
    head = "a" * (TITLE_WORDS_LIMIT - 1) + " "
    title = title_from(head + "tail")

    assert title == "a" * (TITLE_WORDS_LIMIT - 1) + ELLIPSIS


def test_one_unbroken_word_is_cut_hard_rather_than_left_empty() -> None:
    title = title_from("x" * 500)

    assert title == "x" * TITLE_WORDS_LIMIT + ELLIPSIS


def test_a_context_names_a_destination_of_the_allow_list_with_typed_params() -> None:
    assert validated_context(
        {"destination": "playbook", "params": {"playbook_id": PLAYBOOK.upper(), "tab": "versions"}}
    ) == {"destination": "playbook", "params": {"playbook_id": PLAYBOOK, "tab": "versions"}}
    assert validated_context(None) is None


@pytest.mark.parametrize(
    "context",
    [
        {"destination": "https://evil.example", "params": {}},
        {"destination": "playbook", "params": {}},
        {"destination": "playbook", "params": {"playbook_id": "not-an-id"}},
        {"destination": "playbook", "params": {"playbook_id": PLAYBOOK, "tab": "root"}},
        {"destination": "machine", "params": {"machine_id": PLAYBOOK, "extra": "1"}},
        {"destination": "new_playbook", "params": {"q": "x"}},
        {"destination": "fleet", "url": "/x"},
    ],
)
def test_a_context_outside_the_allow_list_is_refused(context: dict[str, object]) -> None:
    with pytest.raises(InvalidContextError):
        validated_context(context)
