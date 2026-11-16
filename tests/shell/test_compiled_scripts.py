"""Compiled scripts, executed on the images they target.

`DESIGN.md` §9 asks for this layer and `PIPELINE_SPEC.md` §9 named its absence: every claim the
compiler makes about a package manager, `install -d`, `rmdir` or `set -e` was true on reading
alone, and until this file no `apk` form had been run by anyone. A verbatim golden test pins the
text; only execution says whether the text does what it claims.

Each script is piped to `bash` on stdin, which is what `curl … | bash` does, rather than written
to a file. That is the only arrangement in which a step that reads stdin can swallow the rest of
the script, so it is the only one in which the `</dev/null` on every subshell is under test.

The oracle is deliberately not the compiler's own guard. Asking `dpkg-query` or `apk info` whether
a package is installed would share every mistake the guard could make; asking whether its binary
is on `PATH` shares none of them.

Containers use the host network. Package downloads stall on a bridge whose MTU exceeds a VPN
tunnel's - a property of the machine, not of anything under test - and a test that flakes for a
reason unrelated to its subject teaches people to ignore it.
"""

from __future__ import annotations

import subprocess
import uuid
from typing import TYPE_CHECKING

import pytest

from src.app.domain.compiler import compile_version
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.playbooks.value_objects.version_step import VersionStep
from src.app.domain.steps.payloads.context import StepContext
from src.app.domain.steps.payloads.modules import (
    CommandPayload,
    DirectoryPayload,
    PackagePayload,
    RawShellPayload,
    StepPayload,
)
from src.app.domain.steps.value_objects.step_hash import StepHash

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

pytestmark = pytest.mark.shell

UBUNTU = "ubuntu:24.04"
DEBIAN = "debian:12-slim"
ALPINE = "alpine:3.22"

# Long enough for a cold `apt-get update` plus an install on a slow mirror, short enough that a
# hung download fails the run instead of holding CI until the job limit.
PACKAGE_TIMEOUT_SECONDS = 600
PLAIN_TIMEOUT_SECONDS = 60


class Box:
    """One container that lives across several runs, because idempotency is a claim about the
    *second* run against the state the first one left."""

    def __init__(self, image: str) -> None:
        self.image = image
        self.container = subprocess.run(
            ["docker", "run", "-d", "--rm", "--network=host", image, "sleep", "infinity"],
            check=True,
            capture_output=True,
            text=True,
            timeout=PLAIN_TIMEOUT_SECONDS,
        ).stdout.strip()
        if image.startswith("alpine"):
            # Alpine ships busybox `sh` and no bash, so the emitted `#!/usr/bin/env bash` has
            # nothing to run under. That is a precondition the product has to state, not
            # something this layer can paper over - see PIPELINE_SPEC.md §9. `--no-cache`
            # leaves no package index behind, so the script's own `apk add` still has to fetch
            # one, which is the §3.3 claim that apk needs no `apt-get update` equivalent.
            self.sh("apk add --no-cache bash", timeout=PACKAGE_TIMEOUT_SECONDS)

    def run(
        self,
        script: str,
        *,
        timeout: int = PACKAGE_TIMEOUT_SECONDS,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        variables = [
            flag for name, value in (env or {}).items() for flag in ("-e", f"{name}={value}")
        ]
        return subprocess.run(
            ["docker", "exec", "-i", *variables, self.container, "bash"],
            input=script,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def sh(self, command: str, *, timeout: int = PLAIN_TIMEOUT_SECONDS) -> str:
        done = subprocess.run(
            ["docker", "exec", self.container, "sh", "-c", command],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        assert done.returncode == 0, f"probe failed: {command}\n{done.stdout}{done.stderr}"
        return done.stdout.strip()

    def has_binary(self, name: str) -> bool:
        return self.sh(f"command -v {name} || true") != ""

    def install(self, package: str) -> None:
        if self.image.startswith("alpine"):
            self.sh(f"apk add --no-cache {package}", timeout=PACKAGE_TIMEOUT_SECONDS)
        else:
            # The lists are wiped afterwards because the images ship without them. Leaving them
            # populated would let the script's install succeed without its own `apt-get update`
            # line, and the test meant to need that line would stop needing it.
            self.sh(
                "apt-get update -qq && DEBIAN_FRONTEND=noninteractive "
                f"apt-get install -y -qq {package} && rm -rf /var/lib/apt/lists/*",
                timeout=PACKAGE_TIMEOUT_SECONDS,
            )

    def remove(self) -> None:
        subprocess.run(
            ["docker", "rm", "-f", self.container],
            capture_output=True,
            timeout=PLAIN_TIMEOUT_SECONDS,
        )


@pytest.fixture
def box() -> Iterator[Callable[[str], Box]]:
    started: list[Box] = []

    def start(image: str) -> Box:
        started.append(Box(image))
        return started[-1]

    yield start
    for each in started:
        each.remove()


def compile_steps(
    *payloads: StepPayload,
    targets: Targets = Targets.of([OsTarget.DEBIAN]),
    version_context: StepContext | None = None,
    step_contexts: dict[int, StepContext] | None = None,
) -> str:
    contexts = step_contexts or {}
    return compile_version(
        version_id=VersionId(uuid.UUID("11111111-2222-3333-4444-555555555555")),
        version_number=1,
        targets=targets,
        version_context=version_context or StepContext(),
        steps=[
            (
                VersionStep(
                    index=index,
                    step_hash=StepHash(f"{index:064x}"),
                    context=contexts.get(index, StepContext()),
                ),
                payload,
            )
            for index, payload in enumerate(payloads)
        ],
    )


def echo(text: str) -> RawShellPayload:
    return RawShellPayload(module="raw_shell", script=f"echo {text}")


@pytest.mark.parametrize(
    ("image", "os_target"),
    [(UBUNTU, OsTarget.UBUNTU), (DEBIAN, OsTarget.DEBIAN), (ALPINE, OsTarget.ALPINE)],
)
def test_a_second_run_reaches_the_same_state_without_an_error(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    """Both branches of both package guards, on both backends. `jq` is installed beforehand so
    the first run has something to remove and the second has nothing - the shape in which a
    `guard && action` guard returns non-zero and `set -e` kills a run that did nothing wrong.

    On the apt images the package index starts empty, so this is also the test that the one
    `apt-get update` line is what makes a fresh box installable at all.
    """
    target = box(image)
    target.install("jq")
    script = compile_steps(
        PackagePayload(module="package", name="nano"),
        PackagePayload(module="package", name="jq", state="absent"),
        DirectoryPayload(module="directory", path="/srv/app", mode="0700"),
        CommandPayload(module="command", argv=["hostname"]),
        RawShellPayload(module="raw_shell", script='test "$APP_ENV" = prod'),
        targets=Targets.of([os_target]),
        version_context=StepContext(env={"APP_ENV": "prod"}),
    )

    states = []
    for _ in range(2):
        done = target.run(script)
        assert done.returncode == 0, done.stdout + done.stderr
        states.append(
            (target.has_binary("nano"), target.has_binary("jq"), target.sh("stat -c %a /srv/app"))
        )

    assert states == [(True, False, "700"), (True, False, "700")]


def test_a_package_removed_but_not_purged_is_installed_again(box: Callable[[str], Box]) -> None:
    """`dpkg -s` exits 0 for a package left in `config-files` state, so a guard built on it skips
    the install and the run exits 0 without the package. `nano` is used because it ships a
    conffile, which is what leaves the record behind after `remove`."""
    target = box(DEBIAN)
    script = compile_steps(PackagePayload(module="package", name="nano"))
    assert target.run(script).returncode == 0
    target.sh("DEBIAN_FRONTEND=noninteractive apt-get remove -y -qq nano")
    assert target.sh("dpkg-query -W -f='${db:Status-Status}' nano") == "config-files"

    done = target.run(script)

    assert done.returncode == 0, done.stdout + done.stderr
    assert target.has_binary("nano")


def test_a_directory_whose_mode_drifted_is_put_back(box: Callable[[str], Box]) -> None:
    target = box(DEBIAN)
    script = compile_steps(DirectoryPayload(module="directory", path="/srv/app", mode="0700"))
    assert target.run(script, timeout=PLAIN_TIMEOUT_SECONDS).returncode == 0
    target.sh("chmod 0777 /srv/app")

    assert target.run(script, timeout=PLAIN_TIMEOUT_SECONDS).returncode == 0

    assert target.sh("stat -c %a /srv/app") == "700"


def test_a_step_that_reads_stdin_does_not_swallow_the_rest_of_the_script(
    box: Callable[[str], Box],
) -> None:
    """Under `curl … | bash` the script *is* stdin. Without `</dev/null` on the subshell, `cat`
    reads every remaining line as data, bash finds nothing left to execute, and the run exits 0
    having skipped every step after this one."""
    target = box(DEBIAN)

    done = target.run(
        compile_steps(RawShellPayload(module="raw_shell", script="cat >/dev/null"), echo("after")),
        timeout=PLAIN_TIMEOUT_SECONDS,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines() == ["after"]


def test_nothing_one_step_changes_reaches_the_next(box: Callable[[str], Box]) -> None:
    """Isolation is the reason the context is a prologue rather than a `cd` at the top. Three
    kinds of leak, one per line: the working directory, a plain variable, and the step's own
    env override, which must not become the next step's inherited value."""
    target = box(DEBIAN)

    done = target.run(
        compile_steps(
            RawShellPayload(module="raw_shell", script="cd /tmp && LEFT=behind"),
            RawShellPayload(
                module="raw_shell",
                script='echo "$PWD" "${LEFT:-unset}" "${ONLY_ONE:-unset}"',
            ),
            step_contexts={0: StepContext(env={"ONLY_ONE": "step-zero"})},
        ),
        timeout=PLAIN_TIMEOUT_SECONDS,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.split() == ["/", "unset", "unset"]


def test_an_unset_secret_stops_the_run_before_the_step_body(box: Callable[[str], Box]) -> None:
    """The banner promises this, and it is the difference between a failed deployment and one
    that ran with an empty password."""
    target = box(DEBIAN)

    done = target.run(
        compile_steps(
            echo("body-ran"), version_context=StepContext(env={"API_TOKEN": "${API_TOKEN}"})
        ),
        timeout=PLAIN_TIMEOUT_SECONDS,
    )

    assert done.returncode != 0
    assert "API_TOKEN: unbound variable" in done.stderr
    assert "body-ran" not in done.stdout


def test_a_non_empty_directory_marked_absent_stops_the_run_and_keeps_its_contents(
    box: Callable[[str], Box],
) -> None:
    """D21: "this directory should not exist" is not "delete whatever is inside it". The run stops
    rather than continuing past a step that did not reach its state."""
    target = box(DEBIAN)
    target.sh("mkdir -p /srv/data && echo keep > /srv/data/file")

    done = target.run(
        compile_steps(
            DirectoryPayload(module="directory", path="/srv/data", state="absent"),
            echo("after"),
        ),
        timeout=PLAIN_TIMEOUT_SECONDS,
    )

    assert done.returncode != 0
    assert "after" not in done.stdout
    assert target.sh("cat /srv/data/file") == "keep"


def test_without_root_a_run_that_installs_stops_before_changing_anything(
    box: Callable[[str], Box],
) -> None:
    target = box("ubuntu:24.04")
    script = compile_steps(
        DirectoryPayload(module="directory", path="/tmp/made-first"),
        PackagePayload(module="package", name="nano"),
        targets=Targets.of([OsTarget.UBUNTU]),
    )

    def as_nobody(*variables: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["docker", "exec", "-i", "-u", "nobody", *variables, target.container, "bash"],
            input=script,
            capture_output=True,
            text=True,
            timeout=PACKAGE_TIMEOUT_SECONDS,
        )

    applied = as_nobody()
    checked = as_nobody("-e", "SCRIPTSH_CHECK=1")

    assert applied.returncode == 1
    assert "must run as root" in applied.stderr
    assert "sudo bash" in applied.stderr
    assert "[1/2]" not in applied.stderr
    assert target.sh("test -e /tmp/made-first && echo yes || echo no") == "no"
    assert "must run as root" not in checked.stderr
    assert checked.returncode == 3
