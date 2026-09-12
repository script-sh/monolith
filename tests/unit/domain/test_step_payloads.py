"""The raw_shell validator, whose body order is hash-visible: the same script put through
these steps in a different order produces different stored bytes, and therefore a different
step, with no error raised anywhere."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.app.domain.steps.payloads.modules import RawShellPayload


def _script(text: str) -> str:
    return RawShellPayload(module="raw_shell", script=text).script


def test_crlf_becomes_lf_without_doubling_the_lines() -> None:
    """The whole reason the validator is one function. \\r\\n must be rewritten before a lone
    \\r; reverse those two and every CRLF becomes two newlines, silently changing the hash of
    every script authored on Windows."""
    assert _script("one\r\ntwo\r\n") == "one\ntwo\n"


def test_a_lone_carriage_return_also_becomes_a_newline() -> None:
    assert _script("one\rtwo") == "one\ntwo"


def test_an_escape_character_is_still_rejected() -> None:
    """The rewrite is not a licence to accept control characters generally: only \\n and \\t
    survive it, and \\r only as input."""
    with pytest.raises(ValidationError):
        RawShellPayload(module="raw_shell", script="echo \x1b[31mred")


@pytest.mark.parametrize("blank", ["", "   ", "\n\n", "\t \n"])
def test_a_script_that_does_nothing_is_rejected(blank: str) -> None:
    with pytest.raises(ValidationError):
        RawShellPayload(module="raw_shell", script=blank)


def test_surrounding_whitespace_survives_intact() -> None:
    """Emptiness is a CHECK, never a rewrite. Stripping would change the bytes and therefore
    the hash, and indentation opening a heredoc or continuing a line is meaningful."""
    padded = "  \n\techo hi\n  "

    assert _script(padded) == padded
