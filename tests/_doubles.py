"""Test doubles for the publish gate.

The gate itself is **not** faked: these tests run the real one with a checker that finds
nothing, so the allowlist, the context rules and the compiler all still apply to every version
a test publishes. Only the subprocess is replaced, because spawning shellcheck for each of
several hundred tests buys nothing that `tests/integration/test_shellcheck_gate.py` does not
already prove.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.common.ports.script_checker import ScriptChecker, ScriptFinding
from src.app.application.playbooks.services.gate import PublishGate
from src.app.domain.playbooks.repositories.compiled_script_repository import (
    CompiledScriptRepository,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from src.app.domain.playbooks.entities.compiled_script import CompiledScript
    from src.app.domain.playbooks.value_objects.identifiers import VersionId


class StubScriptChecker(ScriptChecker):
    async def check(self, fragments: Mapping[str, str]) -> Sequence[ScriptFinding]:
        return []

    async def version(self) -> str:
        return "0.0.0-stub"


def stub_gate() -> PublishGate:
    return PublishGate(StubScriptChecker())


class InMemoryCompiledScripts(CompiledScriptRepository):
    def __init__(self) -> None:
        self.rows: dict[VersionId, CompiledScript] = {}

    async def add(self, compiled: CompiledScript) -> None:
        self.rows[compiled.version_id] = compiled

    async def get(self, version_id: VersionId) -> CompiledScript | None:
        return self.rows.get(version_id)

    async def exists_for(self, version_ids: list[VersionId]) -> set[VersionId]:
        return {v for v in version_ids if v in self.rows}
