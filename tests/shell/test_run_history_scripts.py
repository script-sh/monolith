"""A compiled script reporting its own run home, on real images (`RUN_HISTORY_SPEC.md`).

The listener is on the host and the containers share its network, so `127.0.0.1` reaches it."""

from __future__ import annotations

import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

import pytest

from src.app.domain.playbooks.value_objects.os_target import OsTarget, Targets
from src.app.domain.steps.payloads.modules import RawShellPayload
from tests.shell.test_compiled_scripts import (
    ALPINE,
    DEBIAN,
    PLAIN_TIMEOUT_SECONDS,
    Box,
    box,
    compile_steps,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

pytestmark = pytest.mark.shell

__all__ = ["box"]

RUNS_PATH = "/pull/11111111-2222-3333-4444-555555555555/runs"


class Received:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, list[str]], str | None]] = []


@pytest.fixture
def listener() -> Iterator[tuple[str, Received]]:
    received = Received()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            url = urlsplit(self.path)
            received.requests.append(
                (self.command, url.path, parse_qs(url.query), self.headers.get("Authorization"))
            )
            self.send_response(204)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/", received
    finally:
        server.shutdown()
        server.server_close()


def shell(script: str) -> RawShellPayload:
    return RawShellPayload(module="raw_shell", script=script)


def test_a_failed_run_reports_its_step_and_keeps_its_exit_code_with_curl(
    box: Callable[[str], Box], listener: tuple[str, Received]
) -> None:
    origin, received = listener
    target = box(DEBIAN)
    target.install("curl")

    done = target.run(
        compile_steps(shell("true"), shell("exit 7"), shell("echo never")),
        timeout=PLAIN_TIMEOUT_SECONDS,
        env={"SCRIPTSH_REPORT": origin, "SCRIPTSH_TOKEN": "sspat_example"},
    )

    assert done.returncode == 7
    assert done.stderr.splitlines()[-1] == "script.sh: stopped at step 2 of 3 (exit 7)"
    [(method, path, query, authorization)] = received.requests
    assert (method, path, authorization) == ("POST", RUNS_PATH, "Bearer sspat_example")
    assert {key: value[0] for key, value in query.items() if key != "seconds"} == {
        "status": "failed",
        "step": "2",
        "total": "3",
        "exit": "7",
        "os": "debian-12",
    }
    assert query["seconds"][0].isdigit()


def test_a_finished_run_reports_ok_through_busybox_wget(
    box: Callable[[str], Box], listener: tuple[str, Received]
) -> None:
    origin, received = listener
    target = box(ALPINE)

    done = target.run(
        compile_steps(shell("echo one"), shell("echo two"), targets=Targets.of([OsTarget.ALPINE])),
        timeout=PLAIN_TIMEOUT_SECONDS,
        env={"SCRIPTSH_REPORT": origin.rstrip("/")},
    )

    assert done.returncode == 0
    [(_, path, query, authorization)] = received.requests
    assert (path, authorization) == (RUNS_PATH, None)
    assert (query["status"], query["step"], query["total"], query["exit"]) == (
        ["ok"],
        ["2"],
        ["2"],
        ["0"],
    )
    assert query["os"][0].startswith("alpine-3.")


def test_without_the_variable_nothing_is_sent(
    box: Callable[[str], Box], listener: tuple[str, Received]
) -> None:
    _, received = listener
    target = box(DEBIAN)
    target.install("curl")

    done = target.run(compile_steps(shell("exit 3")), timeout=PLAIN_TIMEOUT_SECONDS)

    assert done.returncode == 3
    assert received.requests == []


def test_an_unreachable_endpoint_changes_nothing_about_the_run(
    box: Callable[[str], Box],
) -> None:
    target = box(DEBIAN)
    target.install("curl")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]

    done = target.run(
        compile_steps(shell("echo fine"), shell("exit 4")),
        timeout=PLAIN_TIMEOUT_SECONDS,
        env={"SCRIPTSH_REPORT": f"http://127.0.0.1:{closed_port}"},
    )

    assert done.returncode == 4
    assert done.stdout == "fine\n"
    assert done.stderr.splitlines()[-1] == "script.sh: stopped at step 2 of 2 (exit 4)"
