"""AV-6: a burst of publishes waits for a few shellcheck slots per process and is refused as busy
once the wait runs out, instead of spawning a process per publish."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from src.app.application.common.ports.script_checker import ScriptCheckerBusyError
from src.app.infrastructure.validation.shellcheck_adapter import ShellcheckAdapter

if TYPE_CHECKING:
    from pathlib import Path


async def test_a_check_that_finds_every_slot_taken_is_refused_as_busy(tmp_path: Path) -> None:
    slow = tmp_path / "shellcheck"
    slow.write_text("#!/bin/sh\nsleep 1\necho '{\"comments\": []}'\n")
    slow.chmod(0o755)
    adapter = ShellcheckAdapter(str(slow), slots=1, queue_seconds=0.2)

    first = asyncio.create_task(adapter.check({"steps.0": "true\n"}))
    await asyncio.sleep(0.05)
    with pytest.raises(ScriptCheckerBusyError):
        await adapter.check({"steps.1": "true\n"})

    assert await first == []
    assert await adapter.check({"steps.2": "true\n"}) == []
