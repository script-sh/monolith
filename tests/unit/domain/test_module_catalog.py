"""The catalog is what a generator builds its output schema from, so a module missing from it is a
module the generator can never emit, and an example that no longer validates teaches it wrong."""

from __future__ import annotations

import pytest
from pydantic import TypeAdapter

from src.app.domain.steps.catalog import CATALOG, ModuleInfo
from src.app.domain.steps.payloads.modules import StepPayload
from src.app.domain.steps.value_objects.module_name import ModuleName


def test_every_module_is_described_exactly_once() -> None:
    assert sorted(info.name for info in CATALOG) == sorted(ModuleName)


@pytest.mark.parametrize("info", CATALOG, ids=[info.name.value for info in CATALOG])
def test_every_example_is_a_valid_step_of_its_own_module(info: ModuleInfo) -> None:
    parsed = TypeAdapter[StepPayload](StepPayload).validate_python(info.example)
    assert isinstance(parsed, info.model)


def test_raw_shell_is_offered_last() -> None:
    assert CATALOG[-1].name is ModuleName.RAW_SHELL
