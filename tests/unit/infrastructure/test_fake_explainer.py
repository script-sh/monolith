"""The offline explainer: a true sentence for every module, and cautions where they belong."""

from __future__ import annotations

from typing import Any

from pydantic import TypeAdapter

from src.app.application.common.ports.script_explainer import ExplanationRequest
from src.app.domain.steps.catalog import CATALOG
from src.app.domain.steps.payloads.modules import StepPayload
from src.app.infrastructure.generation.fake_explainer import FakeScriptExplainer

PAYLOADS: TypeAdapter[StepPayload] = TypeAdapter(StepPayload)


def document(raw: dict[str, Any]) -> dict[str, Any]:
    return PAYLOADS.validate_python(raw).model_dump(mode="json")


async def explain(*steps: dict[str, Any]) -> Any:
    return await FakeScriptExplainer().explain(
        ExplanationRequest(targets=("alpine",), context={}, steps=steps)
    )


async def test_every_module_gets_its_own_sentence() -> None:
    steps = tuple(document(info.example) for info in CATALOG)

    answer = await explain(*steps)

    assert [step.index for step in answer.steps] == list(range(len(CATALOG)))
    assert all(not step.text.startswith("A ") for step in answer.steps)
    assert "apk" in answer.steps[1].text


async def test_cautions_flag_scripts_and_removals_and_nothing_else() -> None:
    answer = await explain(
        document({"module": "package", "name": "nginx"}),
        document({"module": "raw_shell", "script": "echo hi\n"}),
        document({"module": "user", "name": "old", "state": "absent"}),
    )

    assert [caution.split(" ")[1] for caution in answer.cautions] == ["2", "3"]
