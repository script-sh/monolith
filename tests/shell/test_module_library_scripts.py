"""The six library modules, executed on the images they target - each one run twice.

Idempotency is a claim about the second run against the state the first one left, so every test
here runs the same script again and asserts it both succeeds and changes nothing it should not.
The oracles are plain reads (`od`, `id`, `stat`), never the compiler's own guards.

`service` runs against recording stubs of `systemctl`, `rc-update` and `rc-service`, because
containers run no init. That proves the guards issue no command on the second run and that both
init systems are spoken to correctly; it does not prove that systemd starts nginx.
"""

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

# A released checksum file on Alpine's CDN: immutable once published, a few dozen bytes, and served
# from infrastructure built for package-manager load. A general web host rate-limited this suite
# after a handful of runs, which is a flake that teaches people to ignore the layer.
FIXTURE_URL = (
    "https://dl-cdn.alpinelinux.org/alpine/v3.20/releases/x86_64/"
    "alpine-minirootfs-3.20.0-x86_64.tar.gz.sha256"
)
FIXTURE_SHA256 = "7007b3c42c570e465d80f5d1d8401d62d062f53505cb38bff3acbf26f505279d"

_PAYLOAD = TypeAdapter[StepPayload](StepPayload)


def step(**fields: object) -> StepPayload:
    return _PAYLOAD.validate_python(fields)


def run_twice(target: Box, script: str) -> None:
    for attempt in range(2):
        done = target.run(script, timeout=PLAIN_TIMEOUT_SECONDS * 3)
        assert done.returncode == 0, f"run {attempt + 1}:\n{done.stdout}{done.stderr}"


def put(target: Box, path: str, data: str) -> None:
    """Through stdin, so the expected bytes never pass through a shell's quoting."""
    subprocess.run(
        ["docker", "exec", "-i", target.container, "sh", "-c", f"cat > {path}"],
        input=data,
        text=True,
        check=True,
        timeout=PLAIN_TIMEOUT_SECONDS,
    )


def hexdump(target: Box, path: str) -> str:
    return target.sh(f"od -An -c {path} | tr -s ' '")


@pytest.mark.parametrize(("image", "os_target"), TARGETS)
def test_a_file_is_written_byte_for_byte_and_put_back_when_it_drifts(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    """The content carries everything an escaping mistake would expand or eat - a variable, both
    quotes, a backtick, a backslash, a tab - and ends without a newline, which a `$(…)`-based
    comparison would silently get wrong."""
    target = box(image)
    content = "home=$HOME \"q\" 'q' `x` \\n\tend\n  indented\nlast"
    script = compile_steps(
        step(module="file", path="/etc/app.conf", content=content, mode="0600"),
        targets=Targets.of([os_target]),
    )
    put(target, "/expected", content)

    run_twice(target, script)
    assert hexdump(target, "/etc/app.conf") == hexdump(target, "/expected")
    assert target.sh("stat -c %a /etc/app.conf") == "600"

    target.sh("echo tampered >> /etc/app.conf && chmod 0644 /etc/app.conf")
    run_twice(target, script)
    assert hexdump(target, "/etc/app.conf") == hexdump(target, "/expected")
    assert target.sh("stat -c %a /etc/app.conf") == "600"

    removal = compile_steps(
        step(module="file", path="/etc/app.conf", state="absent"), targets=Targets.of([os_target])
    )
    run_twice(target, removal)
    assert target.sh("test -e /etc/app.conf && echo present || echo gone") == "gone"


@pytest.mark.parametrize(("image", "os_target"), TARGETS)
def test_a_line_does_not_fuse_with_a_last_line_lacking_a_newline_and_is_never_doubled(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    target = box(image)
    target.sh("printf 'first' > /etc/app.conf")
    line = "export PATH=$PATH:/opt/bin"

    run_twice(
        target,
        compile_steps(
            step(module="line_in_file", path="/etc/app.conf", line=line),
            targets=Targets.of([os_target]),
        ),
    )
    assert target.sh("cat /etc/app.conf") == f"first\n{line}"
    assert target.sh("grep -cxF 'export PATH=$PATH:/opt/bin' /etc/app.conf") == "1"

    run_twice(
        target,
        compile_steps(
            step(module="line_in_file", path="/etc/app.conf", line=line, state="absent"),
            targets=Targets.of([os_target]),
        ),
    )
    assert target.sh("cat /etc/app.conf") == "first"


@pytest.mark.parametrize(("image", "os_target"), TARGETS)
def test_a_user_is_created_joins_its_groups_and_a_second_run_is_quiet(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    target = box(image)
    if os_target is OsTarget.ALPINE:
        target.sh("addgroup ops && addgroup audit")
    else:
        target.sh("groupadd ops && groupadd audit")
    script = compile_steps(
        step(module="user", name="deploy", shell="/bin/sh", groups=["ops", "audit", "ops"]),
        targets=Targets.of([os_target]),
    )

    run_twice(target, script)

    groups = target.sh("id -nG deploy").split()
    assert {"ops", "audit"} <= set(groups)
    assert target.sh("awk -F: '$1 == \"deploy\" {print $7}' /etc/passwd") == "/bin/sh"

    run_twice(
        target,
        compile_steps(
            step(module="user", name="deploy", state="absent"), targets=Targets.of([os_target])
        ),
    )
    assert target.sh("id -u deploy >/dev/null 2>&1 && echo present || echo gone") == "gone"


@pytest.mark.parametrize(
    ("image", "os_target"), [(UBUNTU, OsTarget.UBUNTU), (DEBIAN, OsTarget.DEBIAN)]
)
def test_a_drifted_login_shell_is_put_back_where_usermod_exists(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    target = box(image)
    script = compile_steps(
        step(module="user", name="deploy", shell="/bin/bash"), targets=Targets.of([os_target])
    )
    run_twice(target, script)
    target.sh("usermod --shell /bin/sh deploy")

    run_twice(target, script)

    assert target.sh("awk -F: '$1 == \"deploy\" {print $7}' /etc/passwd") == "/bin/bash"


@pytest.mark.parametrize(("image", "os_target"), TARGETS)
def test_a_download_is_verified_before_it_lands_and_a_wrong_checksum_leaves_nothing(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    target = box(image)
    if os_target is not OsTarget.ALPINE:
        target.install("curl ca-certificates")

    run_twice(
        target,
        compile_steps(
            step(module="download", url=FIXTURE_URL, path="/opt/fixture", sha256=FIXTURE_SHA256),
            targets=Targets.of([os_target]),
        ),
    )
    assert target.sh("sha256sum < /opt/fixture | cut -c1-64") == FIXTURE_SHA256

    wrong = compile_steps(
        step(module="download", url=FIXTURE_URL, path="/opt/other.txt", sha256="0" * 64),
        targets=Targets.of([os_target]),
    )
    done = target.run(wrong, timeout=PLAIN_TIMEOUT_SECONDS * 3)
    assert done.returncode != 0
    assert "checksum mismatch" in done.stderr
    assert target.sh("ls /opt") == "fixture"


def test_a_download_with_no_fetcher_fails_loudly_instead_of_succeeding_empty(
    box: Callable[[str], Box],
) -> None:
    target = box(DEBIAN)
    assert not target.has_binary("curl")
    assert not target.has_binary("wget")

    done = target.run(
        compile_steps(
            step(module="download", url=FIXTURE_URL, path="/opt/fixture", sha256=FIXTURE_SHA256)
        ),
        timeout=PLAIN_TIMEOUT_SECONDS,
    )

    assert done.returncode != 0
    assert "needs curl or wget" in done.stderr
    assert target.sh("ls /opt") == ""


_SYSTEMCTL_STUB = r"""#!/bin/sh
mkdir -p /var/lib/stub
case "$1" in
  is-enabled) test -f "/var/lib/stub/enabled.$3" ;;
  is-active) test -f "/var/lib/stub/active.$3" ;;
  enable) echo "enable $2" >> /var/lib/stub/log; touch "/var/lib/stub/enabled.$2" ;;
  disable) echo "disable $2" >> /var/lib/stub/log; rm -f "/var/lib/stub/enabled.$2" ;;
  start) echo "start $2" >> /var/lib/stub/log; touch "/var/lib/stub/active.$2" ;;
  stop) echo "stop $2" >> /var/lib/stub/log; rm -f "/var/lib/stub/active.$2" ;;
  *) exit 2 ;;
esac
"""

_RC_UPDATE_STUB = r"""#!/bin/sh
mkdir -p /var/lib/stub
case "$1" in
  show)
    for f in /var/lib/stub/enabled.*; do [ -e "$f" ] && echo "  ${f##*.} | default"; done
    true ;;
  add) echo "enable $2" >> /var/lib/stub/log; touch "/var/lib/stub/enabled.$2" ;;
  del) echo "disable $2" >> /var/lib/stub/log; rm -f "/var/lib/stub/enabled.$2" ;;
esac
"""

_RC_SERVICE_STUB = r"""#!/bin/sh
mkdir -p /var/lib/stub
case "$2" in
  status) test -f "/var/lib/stub/active.$1" ;;
  start) echo "start $1" >> /var/lib/stub/log; touch "/var/lib/stub/active.$1" ;;
  stop) echo "stop $1" >> /var/lib/stub/log; rm -f "/var/lib/stub/active.$1" ;;
esac
"""


def install_stub(target: Box, name: str, body: str) -> None:
    target.sh(f"cat > /usr/local/bin/{name} <<'EOF'\n{body}EOF\nchmod +x /usr/local/bin/{name}")


@pytest.mark.parametrize(("image", "os_target"), TARGETS)
def test_a_service_is_enabled_and_started_once_and_the_second_run_issues_nothing(
    box: Callable[[str], Box], image: str, os_target: OsTarget
) -> None:
    target = box(image)
    if os_target is OsTarget.ALPINE:
        install_stub(target, "rc-update", _RC_UPDATE_STUB)
        install_stub(target, "rc-service", _RC_SERVICE_STUB)
    else:
        install_stub(target, "systemctl", _SYSTEMCTL_STUB)
    # `nginx-debug` catches a word match. The thousands of services listed after `nginx` are
    # more than a pipe buffer holds, so a guard that stops reading at the first match is
    # guaranteed to SIGPIPE its writer - and under pipefail to report the service absent. CI
    # caught that race once with three lines; this makes it deterministic.
    target.sh(
        "mkdir -p /var/lib/stub && cd /var/lib/stub && touch enabled.nginx-debug"
        " && seq 1 6000 | sed 's/^/enabled.zz-decoy-/' | xargs touch"
    )

    run_twice(
        target,
        compile_steps(
            step(module="service", name="nginx", state="started", enabled=True),
            targets=Targets.of([os_target]),
        ),
    )

    assert target.sh("cat /var/lib/stub/log").splitlines() == ["enable nginx", "start nginx"]


def test_a_persisted_sysctl_already_in_effect_is_written_once_and_not_reapplied(
    box: Callable[[str], Box],
) -> None:
    """Alpine only, and a read-only key whose live value already matches: a container cannot
    write kernel parameters, and with the host network a writable one would change the host."""
    target = box(ALPINE)

    run_twice(
        target,
        compile_steps(
            step(module="sysctl", key="kernel.ostype", value="Linux"),
            targets=Targets.of([OsTarget.ALPINE]),
        ),
    )

    assert target.sh("cat /etc/sysctl.d/60-script-sh-kernel.ostype.conf") == "kernel.ostype = Linux"


def test_a_heredoc_in_a_script_writes_its_body_verbatim(box: Callable[[str], Box]) -> None:
    """Heredocs pass the gate since `GROUNDWORK_SPEC.md` H. The subshell wrapper must not have
    broken them: a terminator that is not at column zero never ends the heredoc."""
    target = box(DEBIAN)

    run_twice(
        target,
        compile_steps(
            step(
                module="raw_shell",
                script="cat > /etc/app.conf <<'EOF'\nhome=$HOME\n  kept indent\nEOF\n",
            )
        ),
    )

    assert target.sh("cat /etc/app.conf") == "home=$HOME\n  kept indent"
