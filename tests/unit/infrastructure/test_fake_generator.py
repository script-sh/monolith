"""The offline generator: deterministic, never invalid, and it repairs what it is told to."""

from __future__ import annotations

import pytest
from pydantic import TypeAdapter

from src.app.application.common.ports.step_generator import Finding, GenerationRequest
from src.app.domain.steps.payloads.modules import StepPayload
from src.app.infrastructure.generation.fake_generator import FakeStepGenerator

PAYLOADS: TypeAdapter[StepPayload] = TypeAdapter(StepPayload)
DESCRIPTIONS = [
    "nginx and docker with user deploy, directory /srv/app",
    "PostgreSQL, Redis, fail2ban; ufw with ports 80, 443 and 8080",
    "git curl htop python cron",
]


@pytest.mark.parametrize("os_target", ["ubuntu", "debian", "alpine"])
@pytest.mark.parametrize("description", DESCRIPTIONS)
async def test_every_answer_is_valid_and_repeatable(description: str, os_target: str) -> None:
    request = GenerationRequest(description=description, targets=(os_target,))

    first = await FakeStepGenerator().generate(request)
    second = await FakeStepGenerator().generate(request)

    assert first == second
    assert first.steps
    for step in first.steps:
        PAYLOADS.validate_python(step)


async def test_alpine_gets_alpine_names_and_unpackaged_software_becomes_a_note() -> None:
    answer = await FakeStepGenerator().generate(
        GenerationRequest(description="redis behind ufw", targets=("alpine",))
    )

    assert {"module": "package", "name": "redis", "state": "present"} in answer.steps
    assert not any(step.get("name") == "ufw" for step in answer.steps)
    assert any("ufw" in note for note in answer.notes)


async def test_feedback_drops_exactly_the_blamed_steps() -> None:
    previous = ({"module": "package", "name": "a"}, {"module": "x"}, {"module": "package"})
    answer = await FakeStepGenerator().generate(
        GenerationRequest(
            description="anything",
            targets=("ubuntu",),
            previous_steps=previous,
            feedback=(Finding("steps.1.payload", "bad"), Finding("steps.12.payload", "bad")),
        )
    )

    assert answer.steps == (previous[0], previous[2])


async def test_a_refinement_keeps_the_current_draft_first() -> None:
    current = ({"module": "package", "name": "vim", "state": "present"},)
    answer = await FakeStepGenerator().generate(
        GenerationRequest(description="add nginx", targets=("ubuntu",), current_steps=current)
    )

    assert answer.steps[0] == current[0]
    assert not any(step["module"] == "assert" for step in answer.steps)


@pytest.mark.parametrize(("ports", "warned"), [("80 and 443", True), ("22 and 443", False)])
async def test_the_ssh_warning_appears_only_when_port_22_was_not_asked_for(
    ports: str, warned: bool
) -> None:
    answer = await FakeStepGenerator().generate(
        GenerationRequest(description=f"ufw with ports {ports}", targets=("ubuntu",))
    )

    assert any("Port 22" in note for note in answer.notes) is warned
