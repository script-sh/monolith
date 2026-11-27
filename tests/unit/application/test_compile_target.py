"""What the use case adds to the compilers: the gate runs again for the Dockerfile, and only the
Dockerfile spends the dry-run allowance (`COMPILE_TARGETS_SPEC.md` T2, T7)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.app.application.playbooks.dto.playbook_dto import PullsDTO, StepDTO, VersionDTO
from src.app.application.playbooks.services.gate import PublishGate
from src.app.application.playbooks.services.validate_throttle import ValidateThrottle
from src.app.application.playbooks.use_cases.compile_target import CompileTarget, TargetDTO
from src.app.application.playbooks.use_cases.read_playbooks import GetVersion
from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
from src.app.domain.compiler.targets import Target
from src.app.domain.playbooks.entities.compiled_script import CompiledScript
from src.app.domain.playbooks.value_objects.identifiers import VersionId
from src.app.domain.users.value_objects.user_id import UserId
from tests._doubles import InMemoryCompiledScripts, principal
from tests.unit.application.fakes import FakeRateLimiter
from tests.unit.application.test_generate_steps import FlaggingChecker

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal

ACTOR = principal(UserId(7))
VERSION_ID = VersionId(uuid.UUID("11111111-2222-3333-4444-555555555555"))


class StubVersions(GetVersion):
    def __init__(self, script: str) -> None:
        self.script = script

    async def execute(self, actor: Principal, version_id: VersionId) -> VersionDTO:
        return VersionDTO(
            id=VERSION_ID.value,
            short_id="Ab3dE6gH",
            playbook_id=uuid.uuid4(),
            version_number=1,
            targets=("debian",),
            context={},
            revoked_at=None,
            restored_from_version_id=None,
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            pullable=True,
            pulls=PullsDTO.never(),
            required_variables=(),
            steps=(
                StepDTO(
                    index=0,
                    hash_id="0" * 64,
                    payload={"module": "raw_shell", "script": self.script},
                    context={},
                ),
            ),
        )


async def compile_to(target: Target, script: str, limiter: FakeRateLimiter) -> TargetDTO:
    stored = InMemoryCompiledScripts()
    await stored.add(
        CompiledScript.build(
            version_id=VERSION_ID,
            script="#!/usr/bin/env bash\n",
            compiler_version=5,
            gate_version="0.10.0",
            at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    throttle = ValidateThrottle(limiter, limit=10, window_seconds=60)
    use_case = CompileTarget(
        StubVersions(script),
        stored,
        ValidateSteps(PublishGate(FlaggingChecker()), throttle),
        throttle,
    )
    return await use_case.execute(ACTOR, VERSION_ID, target)


async def test_a_dockerfile_whose_steps_no_longer_pass_the_gate_is_refused() -> None:
    result = await compile_to(Target.DOCKERFILE, "echo flagged", FakeRateLimiter())

    assert (result.ok, result.content) == (False, None)
    assert [f.field.split(".")[:2] for f in result.findings] == [["steps", "0"]]


async def test_only_the_dockerfile_spends_the_dry_run_allowance() -> None:
    limiter = FakeRateLimiter()

    await compile_to(Target.BASH, "echo fine", limiter)
    await compile_to(Target.CLOUD_INIT, "echo fine", limiter)
    assert limiter.hits == {}

    await compile_to(Target.DOCKERFILE, "echo fine", limiter)
    assert sum(limiter.hits.values()) == 1
