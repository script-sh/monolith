"""The library modules' payload rules - each one a way two spellings could become two hashes, or
a value could reach a shell as something other than data."""

from __future__ import annotations

import subprocess

import pytest
from pydantic import TypeAdapter, ValidationError

from src.app.domain.compiler._backends import literal
from src.app.domain.steps.payloads.modules import StepPayload
from src.app.domain.steps.services.step_factory import canonical_step

_PAYLOAD = TypeAdapter[StepPayload](StepPayload)


def parse(**fields: object) -> StepPayload:
    return _PAYLOAD.validate_python(fields)


def test_group_order_and_repetition_do_not_change_the_hash() -> None:
    one = canonical_step(parse(module="user", name="deploy", groups=["sudo", "docker"]))
    other = canonical_step(parse(module="user", name="deploy", groups=["docker", "sudo", "docker"]))

    assert one.hash_id == other.hash_id


def test_no_groups_and_an_empty_list_are_one_step() -> None:
    bare = canonical_step(parse(module="user", name="deploy"))
    empty = canonical_step(parse(module="user", name="deploy", groups=[]))

    assert bare.hash_id == empty.hash_id


def test_a_windows_authored_file_hashes_like_the_same_file_written_on_linux() -> None:
    crlf = canonical_step(parse(module="file", path="/etc/a", content="x\r\ny\r\n"))
    lf = canonical_step(parse(module="file", path="/etc/a", content="x\ny\n"))

    assert crlf.hash_id == lf.hash_id


@pytest.mark.parametrize(
    "fields",
    [
        {"module": "service", "name": "nginx"},
        {"module": "service", "name": "-x", "state": "started"},
        {"module": "service", "name": "nginx\n", "state": "started"},
        {"module": "download", "url": "http://e.com/a", "path": "/a", "sha256": "a" * 64},
        {"module": "download", "url": "https://e.com/$(id)", "path": "/a", "sha256": "a" * 64},
        {"module": "download", "url": "https://e.com/a", "path": "/a", "sha256": "A" * 64},
        {"module": "line_in_file", "path": "/etc/a", "line": "one\ntwo"},
        {"module": "user", "name": "deploy", "groups": ["-rf"]},
        {"module": "sysctl", "key": "kernel", "value": "1"},
        {"module": "sysctl", "key": "net.ipv4.ip_forward", "value": " 1"},
    ],
    ids=[
        "service-says-nothing",
        "service-name-as-option",
        "service-trailing-newline",
        "download-plain-http",
        "download-dollar",
        "download-uppercase-digest",
        "line-two-lines",
        "user-group-as-option",
        "sysctl-key-without-dot",
        "sysctl-padded-value",
    ],
)
def test_a_value_that_would_mean_two_things_is_refused(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _PAYLOAD.validate_python(fields)


@pytest.mark.parametrize(
    "text",
    [
        "plain",
        "$HOME ${X} $(id) `id` \\ \\n \"q\" 'q'",
        "tab\tand\nnewline\n\n",
        "!history ^caret ~tilde *glob ?one [set]",
        "",
    ],
)
def test_a_literal_expands_to_exactly_the_text_it_was_given(text: str) -> None:
    """Judged by bash itself, because the escaping is only right if the shell agrees."""
    done = subprocess.run(
        ["bash", "-c", f"printf '%s' {literal(text)}"],
        capture_output=True,
        text=True,
        check=True,
    )

    assert done.stdout == text
