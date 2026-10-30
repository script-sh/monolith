"""The run report, read the way a person reads it: stderr of a real run (`RUN_REPORT_SPEC.md`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.domain.steps.payloads.modules import RawShellPayload
from tests.shell.test_compiled_scripts import DEBIAN, PLAIN_TIMEOUT_SECONDS, Box, box, compile_steps

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.shell

__all__ = ["box"]


def shell(script: str) -> RawShellPayload:
    return RawShellPayload(module="raw_shell", script=script)


def test_a_finished_run_reports_each_step_and_the_end(box: Callable[[str], Box]) -> None:
    target = box(DEBIAN)

    done = target.run(
        compile_steps(shell("echo out-one"), shell("echo out-two")), timeout=PLAIN_TIMEOUT_SECONDS
    )

    assert done.returncode == 0
    assert done.stdout == "out-one\nout-two\n"
    assert done.stderr.splitlines() == [
        "script.sh: [1/2] raw_shell echo out-one",
        "script.sh: [2/2] raw_shell echo out-two",
        "script.sh: done, 2 steps",
    ]


def test_a_failed_run_names_the_step_it_stopped_at_and_its_exit_code(
    box: Callable[[str], Box],
) -> None:
    target = box(DEBIAN)

    done = target.run(
        compile_steps(shell("true"), shell("exit 7"), shell("echo never")),
        timeout=PLAIN_TIMEOUT_SECONDS,
    )

    assert done.returncode == 7
    assert "never" not in done.stdout
    assert done.stderr.splitlines()[-1] == "script.sh: stopped at step 2 of 3 (exit 7)"
    assert "[3/3]" not in done.stderr
