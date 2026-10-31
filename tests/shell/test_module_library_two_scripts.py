"""`group`, `assert`, `cron` and `template`, executed on the images they target, each twice
(`MODULES_SPEC.md` Part 2). Cron is checked by what lands in the files the daemons read: no
container here runs one, and the claim under test is the file, not the scheduler."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from pydantic import TypeAdapter

from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.steps.payloads.modules import StepPayload
from tests.shell.test_compiled_scripts import (
    ALPINE,
    DEBIAN,
    PLAIN_TIMEOUT_SECONDS,
    UBUNTU,
    Box,
    box,
    compile_steps,
)

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.shell

__all__ = ["box"]

TARGETS = [(UBUNTU, OsTarget.UBUNTU), (DEBIAN, OsTarget.DEBIAN), (ALPINE, OsTarget.ALPINE)]

_PAYLOAD = TypeAdapter[StepPayload](StepPayload)


def step(**fields: object) -> StepPayload:
    return _PAYLOAD.validate_python(fields)


def run(
    target: Box, script: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    exports = [f"--env={name}={value}" for name, value in (env or {}).items()]
    return subprocess.run(
        ["docker", "exec", "-i", *exports, target.container, "bash"],
        input=script,
        capture_output=True,
        text=True,
        timeout=PLAIN_TIMEOUT_SECONDS,
    )


def run_twice(target: Box, script: str, env: dict[str, str] | None = None) -> None:
    for attempt in range(2):
        done = run(target, script, env)
        assert done.returncode == 0, f"run {attempt + 1}:\n{done.stdout}{done.stderr}"


@pytest.mark.parametrize(("image", "os_target"), TARGETS)
def test_a_group_is_created_once_and_removed(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    target = box(image)

    run_twice(
        target, compile_steps(step(module="group", name="ops"), targets=Targets.of([os_target]))
    )
    assert target.sh("grep -c '^ops:' /etc/group") == "1"

    run_twice(
        target,
        compile_steps(
            step(module="group", name="ops", state="absent"), targets=Targets.of([os_target])
        ),
    )
    assert target.sh("grep -c '^ops:' /etc/group || true") == "0"


@pytest.mark.parametrize(("image", "os_target"), TARGETS)
def test_an_assertion_passes_quietly_and_a_failed_one_stops_the_run_naming_why(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    target = box(image)
    arch = target.sh("uname -m")

    run_twice(
        target,
        compile_steps(
            step(module="assert", arch=[arch], commands=["sh"], min_free_mb=1, min_memory_mb=1),
            targets=Targets.of([os_target]),
        ),
    )

    refused = run(
        target,
        compile_steps(
            step(module="assert", commands=["definitely-not-installed"]),
            step(module="file", path="/after", content="reached"),
            targets=Targets.of([os_target]),
        ),
    )
    assert refused.returncode != 0
    assert "required command not found: definitely-not-installed" in refused.stderr
    assert target.sh("test -e /after && echo yes || echo no") == "no"

    too_big = run(
        target,
        compile_steps(
            step(module="assert", min_free_mb=10_000_000), targets=Targets.of([os_target])
        ),
    )
    assert too_big.returncode != 0
    assert "the playbook needs 10000000 MB" in too_big.stderr


@pytest.mark.parametrize(
    ("image", "os_target"), [(UBUNTU, OsTarget.UBUNTU), (DEBIAN, OsTarget.DEBIAN)]
)
def test_a_cron_job_lands_in_cron_d_with_its_percent_escaped(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    """cron would turn a bare % into a newline (N5); the file carries `\\%`."""
    target = box(image)
    target.sh("mkdir -p /etc/cron.d")
    job = step(
        module="cron", name="backup", schedule="@daily", command="tar czf /b/$(date +%F).tgz /srv"
    )

    run_twice(target, compile_steps(job, targets=Targets.of([os_target])))

    assert target.sh("tail -n1 /etc/cron.d/script-sh-backup") == (
        "0 0 * * * root tar czf /b/$(date +\\%F).tgz /srv"
    )
    assert target.sh("stat -c %a /etc/cron.d/script-sh-backup") == "644"
    assert target.sh("ls /etc/cron.d | grep script-sh") == "script-sh-backup"


def test_an_alpine_cron_entry_is_replaced_not_duplicated_and_leaves_its_neighbours(
    box: Callable[[str], Box],
) -> None:
    """The marker is matched as the exact end of a line (N6): removing `web` must not touch
    `web-2`, and a changed schedule must replace the line rather than add a second one."""
    target = box(ALPINE)
    neighbour = step(module="cron", name="web-2", schedule="5 * * * *", command="true")
    run_twice(target, compile_steps(neighbour, targets=Targets.of([OsTarget.ALPINE])))

    for schedule in ("@hourly", "30 2 * * *"):
        run_twice(
            target,
            compile_steps(
                step(module="cron", name="web", schedule=schedule, command="echo hi"),
                targets=Targets.of([OsTarget.ALPINE]),
            ),
        )

    entries = target.sh("grep 'script.sh:' /etc/crontabs/root").splitlines()
    assert entries == ["5 * * * * true # script.sh:web-2", "30 2 * * * echo hi # script.sh:web"]

    run_twice(
        target,
        compile_steps(
            step(module="cron", name="web", schedule="@daily", command="x", state="absent"),
            targets=Targets.of([OsTarget.ALPINE]),
        ),
    )
    assert target.sh("grep 'script.sh:' /etc/crontabs/root") == "5 * * * * true # script.sh:web-2"


@pytest.mark.parametrize(("image", "os_target"), TARGETS)
def test_a_template_expands_its_placeholders_and_nothing_else(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    target = box(image)
    script = compile_steps(
        step(
            module="template",
            path="/etc/app.env",
            content="DB=${DB_PASSWORD}\nproxy_set_header Host $host;\n`x` $(y)\n",
            mode="0600",
        ),
        targets=Targets.of([os_target]),
    )

    run_twice(target, script, {"DB_PASSWORD": "s3cr3t'\"$"})

    assert target.sh("cat /etc/app.env") == (
        "DB=s3cr3t'\"$\nproxy_set_header Host $host;\n`x` $(y)"
    )
    assert target.sh("stat -c %a /etc/app.env") == "600"

    unset = run(target, script)
    assert unset.returncode != 0
    assert "DB_PASSWORD" in unset.stderr
