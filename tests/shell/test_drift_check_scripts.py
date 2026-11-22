"""A check run on real images (`DRIFT_SPEC.md`): it names what would change and changes nothing."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import (
    AssertPayload,
    DirectoryPayload,
    FilePayload,
    PackagePayload,
    RawShellPayload,
)
from tests.shell.test_compiled_scripts import ALPINE, DEBIAN, Box, box, compile_steps

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.shell

__all__ = ["box"]

CHECK = {"SCRIPTSH_CHECK": "1"}


def playbook(os_target: OsTarget) -> str:
    return compile_steps(
        PackagePayload(module="package", name="jq"),
        DirectoryPayload(module="directory", path="/srv/app", mode="0750"),
        FilePayload(module="file", path="/srv/app/motd", content="hello\n", mode="0644"),
        RawShellPayload(module="raw_shell", script="touch /srv/ran"),
        targets=Targets.of([os_target]),
    )


@pytest.mark.parametrize(
    ("image", "os_target"), [(DEBIAN, OsTarget.DEBIAN), (ALPINE, OsTarget.ALPINE)]
)
def test_a_check_names_what_would_change_and_changes_nothing(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    machine = box(image)
    script = playbook(os_target)

    before = machine.run(script, env=CHECK)
    untouched = machine.sh("test -e /srv/app && echo present || echo absent")
    has_jq = machine.has_binary("jq")
    applied = machine.run(script)
    after = machine.run(script, env=CHECK)
    machine.sh("chmod 0600 /srv/app/motd")
    drifted = machine.run(script, env=CHECK)

    assert before.returncode == 3, before.stderr
    assert "would change: 1,2,3; not checked: 4" in before.stderr
    assert (untouched, has_jq) == ("absent", False)
    assert applied.returncode == 0, applied.stderr
    assert after.returncode == 0, after.stderr
    assert "would change: none; not checked: 4" in after.stderr
    assert drifted.returncode == 3
    assert "would change: 3;" in drifted.stderr


def test_an_ordinary_run_still_stops_at_a_failing_command_inside_a_step(
    box: Callable[[str], Box],
) -> None:
    """D4: the runner reads a step's status without `||`, which would turn errexit off inside."""
    machine = box(DEBIAN)

    ran = machine.run(
        compile_steps(RawShellPayload(module="raw_shell", script="false\ntouch /srv-after-false"))
    )

    assert ran.returncode == 1
    assert "stopped at step 1 of 1" in ran.stderr
    assert machine.sh("test -e /srv-after-false && echo yes || echo no") == "no"


def test_a_step_cannot_switch_a_check_off_and_apply(box: Callable[[str], Box]) -> None:
    """The gate refuses these names; this is the script holding even when one reaches it."""
    machine = box(DEBIAN)
    script = compile_steps(
        FilePayload(module="file", path="/srv/written", content="x\n", mode="0644"),
        step_contexts={0: StepContext(env={"SCRIPTSH_CHECK": ""})},
    )

    checked = machine.run(script, env=CHECK)

    assert checked.returncode != 0
    assert machine.sh("test -e /srv/written && echo present || echo absent") == "absent"


def test_an_assert_path_is_text_and_never_runs(box: Callable[[str], Box]) -> None:
    machine = box(DEBIAN)
    path = "/srv/$(touch /srv/ran)"
    machine.sh(f"mkdir -p '{path}'")
    script = compile_steps(
        AssertPayload(module="assert", path=path, min_free_mb=10_000_000),
    )

    for env in (CHECK, {}):
        machine.run(script, env=env)

    assert machine.sh("test -e /srv/ran && echo present || echo absent") == "absent"
