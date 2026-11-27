"""The one place a subprocess is spawned.

Two invocations per publish and not one per step: shellcheck takes many files at once and reports
each finding against the file it came from, which is what gives a finding its step number. A spawn
per step would make a 256-step publish slow for no extra signal.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.script_checker import (
    ScriptChecker,
    ScriptCheckerBusyError,
    ScriptCheckerUnavailableError,
    ScriptFinding,
)
from src.app.application.playbooks.services.gate import SUPPRESSED_CHECKS

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_TIMEOUT_SECONDS: Final = 20.0

# AV-6: a process runs at most this many checks at once, so a burst of publishes cannot fill the
# pids limit or the scratch tmpfs; a check that waits longer than the queue time for a slot is
# refused as busy (`503 gate_busy`) rather than queued without end.
CHECK_SLOTS: Final = 2
CHECK_QUEUE_SECONDS: Final = 10.0

# The container runs with a read-only root filesystem and /tmp as its only writable mount, a
# 16 MiB tmpfs. Writing beside the working directory gets EROFS in production while passing every
# local test, and by the fail-closed rule that would turn every publish into a 503.
_SCRATCH_ROOT: Final = Path("/tmp")


class ShellcheckAdapter(ScriptChecker):
    def __init__(
        self,
        binary: str = "shellcheck",
        *,
        slots: int = CHECK_SLOTS,
        queue_seconds: float = CHECK_QUEUE_SECONDS,
    ) -> None:
        self._binary = binary
        self._slots = asyncio.Semaphore(slots)
        self._queue_seconds = queue_seconds

    async def check(self, fragments: Mapping[str, str]) -> Sequence[ScriptFinding]:
        if not fragments:
            return []
        try:
            await asyncio.wait_for(self._slots.acquire(), self._queue_seconds)
        except TimeoutError as cause:
            raise ScriptCheckerBusyError("every shellcheck slot stayed taken") from cause
        try:
            return await self._check(fragments)
        except OSError as cause:
            raise ScriptCheckerUnavailableError(str(cause)) from cause
        finally:
            self._slots.release()

    async def _check(self, fragments: Mapping[str, str]) -> Sequence[ScriptFinding]:
        with TemporaryDirectory(dir=_SCRATCH_ROOT) as scratch:
            # The label becomes the file name, so the file name can carry it back: shellcheck
            # reports a path and nothing else about where a fragment came from.
            paths = {}
            for label, source in fragments.items():
                path = Path(scratch) / f"{label}.sh"
                path.write_text(source, encoding="utf-8")
                paths[str(path)] = label

            payload = await self._run(
                "--shell=bash",
                "--severity=info",
                "--format=json1",
                # Hermetic: without it shellcheck reads .shellcheckrc from the fragment's
                # directory, its parents and the home directory, so a file nobody reviewed
                # could change the verdict while gate_version went on saying the same thing.
                "--norc",
                *(f"--exclude={code}" for code in SUPPRESSED_CHECKS),
                *paths,
            )

        return self._findings(payload, paths)

    async def version(self) -> str:
        output = await self._run("--version", expect_findings=False)
        for line in output.splitlines():
            if line.startswith("version:"):
                return line.removeprefix("version:").strip()
        raise ScriptCheckerUnavailableError("shellcheck did not report a version.")

    async def _run(self, *arguments: str, expect_findings: bool = True) -> str:
        try:
            process = await asyncio.create_subprocess_exec(
                self._binary,
                *arguments,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as cause:
            raise ScriptCheckerUnavailableError(str(cause)) from cause

        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), _TIMEOUT_SECONDS)
        except TimeoutError as cause:
            process.kill()
            await process.wait()
            raise ScriptCheckerUnavailableError("shellcheck timed out.") from cause

        # 1 means it found something, which is the normal outcome of a check and not a failure of
        # the tool. Anything else - 2 for a usage error, 126 and 127 for a binary that will not
        # run - is the tool failing, and the gate must refuse rather than treat it as a pass.
        allowed = {0, 1} if expect_findings else {0}
        if process.returncode not in allowed:
            raise ScriptCheckerUnavailableError(
                f"shellcheck exited {process.returncode}: {stderr.decode(errors='replace')[:200]}"
            )
        return stdout.decode()

    @staticmethod
    def _findings(payload: str, labels: Mapping[str, str]) -> list[ScriptFinding]:
        # Keyed by basename as well as by full path: shellcheck echoes the path it was given,
        # and a mismatch here would silently drop every finding rather than fail loudly.
        by_name = {Path(path).name: label for path, label in labels.items()}
        try:
            comments = json.loads(payload)["comments"]
        except (ValueError, KeyError, TypeError) as cause:
            raise ScriptCheckerUnavailableError("shellcheck produced no readable report.") from (
                cause
            )

        return [
            ScriptFinding(
                label=labels.get(comment["file"]) or by_name[Path(comment["file"]).name],
                code=f"SC{comment['code']}",
                line=int(comment["line"]),
                message=str(comment["message"]),
            )
            for comment in comments
        ]
