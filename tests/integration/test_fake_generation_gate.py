"""Every draft the offline generator writes passes the real gate on every target, so a local run
without a key shows generation working rather than the repair loop giving up."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.application.common.ports.step_generator import GenerationRequest
from src.app.application.playbooks.dto.commands import NewStepCommand
from src.app.application.playbooks.services.gate import PublishGate
from src.app.application.playbooks.services.validate_throttle import ValidateThrottle
from src.app.application.playbooks.use_cases.generate_steps import _parse
from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
from src.app.infrastructure.generation.fake_generator import FakeStepGenerator
from src.app.infrastructure.validation.shellcheck_adapter import ShellcheckAdapter
from tests.integration.test_module_library_gate import ONE_TARGET_PER_FAMILY
from tests.unit.application.fakes import FakeRateLimiter

if TYPE_CHECKING:
    from src.app.domain.playbooks.value_objects.os_target import OsTarget

pytestmark = pytest.mark.integration

DESCRIPTIONS = [
    "nginx and docker with user deploy, directory /srv/app",
    "PostgreSQL, Redis, fail2ban; ufw with ports 80, 443 and 8080",
    "git curl htop python cron",
]


@pytest.mark.parametrize("os_target", ONE_TARGET_PER_FAMILY)
@pytest.mark.parametrize("description", DESCRIPTIONS)
async def test_the_offline_generator_passes_the_real_gate(
    description: str, os_target: OsTarget
) -> None:
    answer = await FakeStepGenerator().generate(
        GenerationRequest(description=description, targets=(os_target,))
    )
    payloads, problems = _parse(answer.steps)
    validate = ValidateSteps(
        PublishGate(ShellcheckAdapter()),
        ValidateThrottle(FakeRateLimiter(), limit=1, window_seconds=1),
    )

    result = await validate.run(
        targets=(os_target,),
        context=None,
        steps=[NewStepCommand(payload=payload) for payload in payloads],
    )

    assert problems == ()
    assert result.ok, result.findings
