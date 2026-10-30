"""Part 2 payload rules and the template escaper, the latter judged by bash itself."""

from __future__ import annotations

import os
import subprocess

import pytest
from pydantic import TypeAdapter, ValidationError

from src.app.domain.compiler._backends import template_literal
from src.app.domain.compiler.variables import required_variables
from src.app.domain.steps.payloads.modules import StepPayload
from src.app.domain.steps.services.step_factory import canonical_step

_PAYLOAD = TypeAdapter[StepPayload](StepPayload)


@pytest.mark.parametrize(
    "fields",
    [
        {"module": "assert"},
        {"module": "assert", "arch": []},
        {"module": "cron", "name": "x", "schedule": "@reboot", "command": "true"},
        {"module": "cron", "name": "x", "schedule": "* * * *", "command": "true"},
        {"module": "cron", "name": "a.b", "schedule": "@daily", "command": "true"},
        {"module": "cron", "name": "x", "schedule": "@daily", "command": "a\nb"},
        {"module": "group", "name": "-g"},
    ],
    ids=[
        "assert-checks-nothing",
        "assert-empty-list",
        "cron-reboot",
        "cron-four-fields",
        "cron-dotted-name",
        "cron-two-lines",
        "group-as-option",
    ],
)
def test_a_step_that_would_mean_nothing_or_two_things_is_refused(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _PAYLOAD.validate_python(fields)


def test_an_assert_list_is_a_set() -> None:
    one = canonical_step(
        _PAYLOAD.validate_python({"module": "assert", "commands": ["tar", "curl"]})
    )
    other = canonical_step(
        _PAYLOAD.validate_python({"module": "assert", "commands": ["curl", "tar", "curl"]})
    )

    assert one.hash_id == other.hash_id


def test_a_template_expands_braced_placeholders_and_keeps_every_other_dollar() -> None:
    text = "pw=${DB_PASSWORD} host=$host cmd=$(id) tick=`id` slash=\\n quote=\"'"

    done = subprocess.run(
        ["bash", "-uc", f"printf '%s' {template_literal(text)}"],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "DB_PASSWORD": "s3cret$"},
    )

    assert done.stdout == text.replace("${DB_PASSWORD}", "s3cret$")


def test_template_placeholders_are_required_variables() -> None:
    assert required_variables([], [], ["a=${API_KEY}\nb=$not_this"]) == ["API_KEY"]
