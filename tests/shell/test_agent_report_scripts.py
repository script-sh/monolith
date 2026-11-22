"""Who sends a run report, and how a token travels (compiler v12, SIGNING_V2 V7).

The agent sets `SCRIPTSH_REPORT_FILE` and posts the report itself, so the script only writes it. A
`curl | bash` user's `SCRIPTSH_TOKEN` goes to curl in a header file, never on its command line,
and a machine with only BusyBox wget skips a token's report instead of exposing it."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import parse_qs

import pytest

from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.steps.payloads.modules import (
    DirectoryPayload,
    FilePayload,
    PackagePayload,
    RawShellPayload,
)
from tests.shell.test_compiled_scripts import (
    ALPINE,
    DEBIAN,
    PLAIN_TIMEOUT_SECONDS,
    Box,
    box,
    compile_steps,
)
from tests.shell.test_run_history_scripts import RUNS_PATH, Received, listener

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.shell

__all__ = ["box", "listener"]

TOKEN = "sspat_never_on_a_command_line"
REPORT_FILE = "/tmp/scriptsh-report"
RECORDING_CURL = """#!/bin/sh
printf '%s\\n' "$*" > /tmp/curl-args
for arg in "$@"; do
  case "$arg" in
    @*) stat -c '%a' "${arg#@}" > /tmp/header-mode ;;
  esac
done
exec /usr/bin/curl "$@"
"""


def test_with_a_report_file_the_script_writes_the_report_and_sends_nothing(
    box: Callable[[str], Box], listener: tuple[str, Received]
) -> None:
    """Every field the agent posts comes from the script: packages, drifted, unchecked, step, os.
    `SCRIPTSH_REPORT` and a token are set too, and still nothing leaves the machine."""
    origin, received = listener
    target = box(DEBIAN)
    target.install("curl")
    target.sh(f"install -m 0600 /dev/null {REPORT_FILE}")

    done = target.run(
        compile_steps(
            PackagePayload(module="package", name="libc6"),
            DirectoryPayload(module="directory", path="/srv/app", mode="0750"),
            FilePayload(module="file", path="/srv/app/motd", content="hello\n", mode="0644"),
            RawShellPayload(module="raw_shell", script="touch /srv/ran"),
        ),
        timeout=PLAIN_TIMEOUT_SECONDS,
        env={
            "SCRIPTSH_CHECK": "1",
            "SCRIPTSH_REPORT_FILE": REPORT_FILE,
            "SCRIPTSH_REPORT": origin,
            "SCRIPTSH_TOKEN": TOKEN,
        },
    )
    report = parse_qs(target.sh(f"cat {REPORT_FILE}"), keep_blank_values=True)

    assert done.returncode == 3, done.stderr
    assert received.requests == []
    assert {key: report[key] for key in ("step", "total", "drifted", "unchecked", "os")} == {
        "step": ["4"],
        "total": ["4"],
        "drifted": ["2,3"],
        "unchecked": ["4"],
        "os": ["debian-12"],
    }
    assert report["packages"] == [
        "glibc=" + target.sh("dpkg-query -W -f='${source:Version}' libc6")
    ]
    assert report["status"][0]
    assert target.sh(f"stat -c '%a' {REPORT_FILE}") == "600"


def test_a_token_reaches_curl_in_a_private_header_file_and_never_in_its_arguments(
    box: Callable[[str], Box], listener: tuple[str, Received]
) -> None:
    origin, received = listener
    target = box(DEBIAN)
    target.install("curl")
    target.sh(
        f"cat > /usr/local/bin/curl <<'EOF'\n{RECORDING_CURL}EOF\nchmod 0755 /usr/local/bin/curl"
    )

    done = target.run(
        compile_steps(RawShellPayload(module="raw_shell", script="true")),
        timeout=PLAIN_TIMEOUT_SECONDS,
        env={"SCRIPTSH_REPORT": origin, "SCRIPTSH_TOKEN": TOKEN},
    )

    assert done.returncode == 0, done.stderr
    [(_, path, _, authorization)] = received.requests
    assert (path, authorization) == (RUNS_PATH, f"Bearer {TOKEN}")
    assert TOKEN not in target.sh("cat /tmp/curl-args")
    assert target.sh("cat /tmp/header-mode") == "600"
    assert target.sh(f"grep -rl {TOKEN} /tmp || true") == ""


def test_busybox_wget_alone_skips_a_tokens_report_and_says_so(
    box: Callable[[str], Box], listener: tuple[str, Received]
) -> None:
    """BusyBox wget has no header file, so the token would sit on its command line. An
    anonymous report still goes out through wget (`test_run_history_scripts.py`)."""
    origin, received = listener
    target = box(ALPINE)
    assert not target.has_binary("curl")
    assert target.has_binary("wget")

    done = target.run(
        compile_steps(
            RawShellPayload(module="raw_shell", script="echo fine"),
            targets=Targets.of([OsTarget.ALPINE]),
        ),
        timeout=PLAIN_TIMEOUT_SECONDS,
        env={"SCRIPTSH_REPORT": origin, "SCRIPTSH_TOKEN": TOKEN},
    )

    assert done.returncode == 0, done.stderr
    assert received.requests == []
    assert "script.sh: run not reported: sending SCRIPTSH_TOKEN needs curl" in done.stderr
