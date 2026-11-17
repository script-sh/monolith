"""The catalog is what a generator builds its output schema from, so a module missing from it is a
module the generator can never emit, and an example that no longer validates teaches it wrong."""

from __future__ import annotations

from pydantic import TypeAdapter, ValidationError

from src.app.domain.steps.catalog import CATALOG
from src.app.domain.steps.payloads.modules import StepPayload
from src.app.domain.steps.value_objects.module_name import ModuleName


def test_every_module_is_described_exactly_once() -> None:
    assert sorted(info.name for info in CATALOG) == sorted(ModuleName)


def test_every_example_is_a_valid_step_of_its_own_module() -> None:
    adapter = TypeAdapter[StepPayload](StepPayload)
    failures: list[str] = []
    for info in CATALOG:
        try:
            parsed = adapter.validate_python(info.example)
        except ValidationError as error:
            failures.append(f"{info.name.value}: {error}")
            continue
        if not isinstance(parsed, info.model):
            failures.append(f"{info.name.value}: parsed as {type(parsed).__name__}")

    assert not failures, "\n".join(failures)


def test_raw_shell_is_offered_last() -> None:
    assert CATALOG[-1].name is ModuleName.RAW_SHELL
