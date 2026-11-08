"""The produce-check-repair loop and its quota (`GENERATION_SPEC.md` D3-D7)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from src.app.application.ai.resolve import PlatformModel
from src.app.application.common.ports.script_checker import ScriptChecker, ScriptFinding
from src.app.application.common.ports.step_generator import (
    GeneratorAnswer,
    GeneratorUnavailableError,
    StepGenerator,
)
from src.app.application.playbooks.dto.commands import NewStepCommand
from src.app.application.playbooks.services.gate import PublishGate
from src.app.application.playbooks.services.generation_quota import GenerationQuota
from src.app.application.playbooks.services.validate_throttle import ValidateThrottle
from src.app.application.playbooks.use_cases.generate_steps import (
    MAX_ATTEMPTS,
    GenerateSteps,
    GetGenerationStatus,
)
from src.app.application.playbooks.use_cases.validate_steps import ValidateSteps
from src.app.core.errors.base import TooManyRequestsError
from src.app.domain.playbooks.errors.generation_errors import (
    GenerationDisabledError,
    GenerationFailedError,
    GenerationRefusedError,
    GenerationUnavailableError,
)
from src.app.domain.playbooks.errors.playbook_errors import InvalidOsTargetError
from src.app.domain.steps.payloads.modules import PackagePayload
from src.app.domain.users.value_objects.user_id import UserId
from tests._doubles import principal
from tests.ai_doubles import FixedAdapters, resolver
from tests.unit.application.fakes import FakeRateLimiter, FakeUnitOfWork

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from src.app.application.common.ports.step_generator import GenerationRequest

ACTOR = principal(UserId(7))
NGINX = {"module": "package", "name": "nginx"}
FLAGGED = {"module": "raw_shell", "script": "echo flagged\n"}
UNKNOWN = {"module": "teleport"}


class FlaggingChecker(ScriptChecker):
    """Reports every fragment that contains `flagged`, so a test decides what fails the gate."""

    async def check(self, fragments: Mapping[str, str]) -> Sequence[ScriptFinding]:
        return [
            ScriptFinding(label=label, code="SC2086", line=1, message="Double quote it.")
            for label, text in fragments.items()
            if label.startswith("steps.") and "flagged" in text
        ]

    async def version(self) -> str:
        return "0.10.0"


class ScriptedGenerator(StepGenerator):
    def __init__(self, *answers: GeneratorAnswer | Exception, available: bool = True) -> None:
        self.answers = list(answers)
        self.requests: list[GenerationRequest] = []
        self._available = available

    @property
    def available(self) -> bool:
        return self._available

    async def generate(self, request: GenerationRequest) -> GeneratorAnswer:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def steps(*documents: dict[str, Any]) -> GeneratorAnswer:
    return GeneratorAnswer(title="Web", steps=documents, notes=("A note.",))


def use_case(
    generator: StepGenerator, limiter: FakeRateLimiter | None = None, limit: int = 5
) -> GenerateSteps:
    limiter = limiter or FakeRateLimiter()
    validate = ValidateSteps(
        PublishGate(FlaggingChecker()), ValidateThrottle(limiter, limit=1, window_seconds=60)
    )
    return GenerateSteps(
        resolver(platform=PlatformModel(None, "fake") if generator.available else None),
        FixedAdapters(generator=generator),
        GenerationQuota(limiter, limit=limit),
        validate,
        FakeUnitOfWork(),
    )


async def generate(
    generator: StepGenerator,
    limiter: FakeRateLimiter | None = None,
    *,
    targets: Sequence[str] = ("ubuntu",),
    current: Sequence[NewStepCommand] = (),
) -> Any:
    return await use_case(generator, limiter).execute(
        ACTOR, None, description="a web server", targets=targets, steps=current
    )


async def test_a_valid_first_answer_costs_one_attempt_and_skips_the_dry_run_throttle() -> None:
    limiter = FakeRateLimiter()
    generator = ScriptedGenerator(steps(NGINX))

    result = await generate(generator, limiter)

    assert result.ok
    assert result.attempts == 1
    assert [step.module for step in result.steps] == ["package"]
    assert result.remaining == 4
    # Only the quota key was hit: the dry-run throttle would cap generation at its own limit.
    assert set(limiter.hits) == {"generate:user:7"}


async def test_a_schema_error_is_fed_back_and_the_repaired_answer_wins() -> None:
    generator = ScriptedGenerator(steps(NGINX, UNKNOWN), steps(NGINX))

    result = await generate(generator)

    assert result.ok
    assert result.attempts == 2
    retry = generator.requests[1]
    assert retry.previous_steps == (NGINX, UNKNOWN)
    assert [finding.field for finding in retry.feedback] == ["steps.1.payload"]


async def test_gate_findings_are_fed_back_with_the_field_they_blame() -> None:
    generator = ScriptedGenerator(steps(NGINX, FLAGGED), steps(NGINX))

    result = await generate(generator)

    assert result.ok
    assert generator.requests[1].feedback[0].field.startswith("steps.1")


async def test_at_the_cap_the_attempt_with_fewest_findings_comes_back_unpublishable() -> None:
    fewest = steps(NGINX, FLAGGED)
    more = steps(FLAGGED, FLAGGED)
    generator = ScriptedGenerator(fewest, more, more)

    result = await generate(generator)

    assert not result.ok
    assert len(generator.requests) == MAX_ATTEMPTS
    assert result.attempts == MAX_ATTEMPTS
    assert [step.module for step in result.steps] == ["package", "raw_shell"]
    assert [finding.field.split(".")[1] for finding in result.findings] == ["1"]


async def test_no_schema_valid_attempt_is_a_failure_not_an_empty_draft() -> None:
    generator = ScriptedGenerator(steps(UNKNOWN))

    with pytest.raises(GenerationFailedError):
        await generate(generator)

    assert len(generator.requests) == MAX_ATTEMPTS


async def test_an_empty_answer_is_repaired_rather_than_returned() -> None:
    generator = ScriptedGenerator(steps(), steps(NGINX))

    result = await generate(generator)

    assert result.attempts == 2
    assert generator.requests[1].feedback[0].field == "steps"


async def test_a_refusal_is_not_retried_and_carries_the_models_sentence() -> None:
    limiter = FakeRateLimiter()
    generator = ScriptedGenerator(GeneratorAnswer(refusal="  I will not do that. "))

    with pytest.raises(GenerationRefusedError) as refused:
        await generate(generator, limiter)

    assert refused.value.message == "I will not do that."
    assert len(generator.requests) == 1
    assert limiter.hits == {"generate:user:7": 1}


async def test_the_current_draft_reaches_the_generator_as_canonical_documents() -> None:
    generator = ScriptedGenerator(steps(NGINX))
    current = [NewStepCommand(payload=PackagePayload(module="package", name="git"))]

    await generate(generator, current=current)

    assert generator.requests[0].current_steps == (
        {"module": "package", "name": "git", "state": "present"},
    )


async def test_a_spent_quota_refuses_before_the_provider_is_called() -> None:
    limiter = FakeRateLimiter()
    limiter.hits["generate:user:7"] = 5
    generator = ScriptedGenerator(steps(NGINX))

    with pytest.raises(TooManyRequestsError):
        await generate(generator, limiter)

    assert generator.requests == []


async def test_an_unreachable_quota_store_fails_closed() -> None:
    limiter = FakeRateLimiter()
    limiter.unavailable = True
    generator = ScriptedGenerator(steps(NGINX))

    with pytest.raises(GenerationUnavailableError):
        await generate(generator, limiter)

    assert generator.requests == []


async def test_a_request_that_cannot_succeed_costs_nothing() -> None:
    limiter = FakeRateLimiter()

    with pytest.raises(InvalidOsTargetError):
        await generate(ScriptedGenerator(steps(NGINX)), limiter, targets=("windows",))
    with pytest.raises(GenerationDisabledError):
        await generate(ScriptedGenerator(steps(NGINX), available=False), limiter)

    assert limiter.hits == {}


async def test_a_provider_failure_is_unavailable_and_still_counted() -> None:
    limiter = FakeRateLimiter()

    with pytest.raises(GenerationUnavailableError):
        await generate(ScriptedGenerator(GeneratorUnavailableError("503")), limiter)

    assert limiter.hits == {"generate:user:7": 1}


async def test_status_reads_usage_without_spending_it_and_survives_a_down_store() -> None:
    limiter = FakeRateLimiter()
    limiter.hits["generate:user:7"] = 2
    status = GetGenerationStatus(resolver(), GenerationQuota(limiter, limit=5))

    first = await status.execute(ACTOR, None)
    second = await status.execute(ACTOR, None)
    limiter.unavailable = True
    down = await status.execute(ACTOR, None)

    assert (first.used, second.used, first.daily_limit) == (2, 2, 5)
    assert down.used == 0
