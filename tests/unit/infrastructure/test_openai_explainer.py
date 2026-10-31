"""The OpenAI-compatible explainer against a mocked transport (`EXPLAIN_SPEC.md`)."""

from __future__ import annotations

import json

import respx

from src.app.application.common.ports.script_explainer import ExplanationRequest, StepExplanation
from src.app.infrastructure.generation.openai_explainer import OpenAiScriptExplainer
from src.app.infrastructure.generation.prompt import explanation_schema
from tests.unit.infrastructure.test_openai_generator import BASE, client, completion

REQUEST = ExplanationRequest(
    targets=("debian",),
    context={"env": {"APP_ENV": "prod"}},
    steps=(
        {"module": "package", "name": "nginx", "state": "present"},
        {"module": "raw_shell", "script": "rm -rf /tmp/cache\n"},
    ),
)


@respx.mock
async def test_the_steps_go_out_with_their_index_and_the_answer_is_read_back() -> None:
    route = respx.post(f"{BASE}/chat/completions").respond(
        json=completion(
            json.dumps(
                {
                    "summary": "Nginx.",
                    "steps": [
                        {"index": 0, "text": "Installs nginx."},
                        {"index": "1", "text": "string index"},
                        {"index": True, "text": "boolean index"},
                        {"text": "no index"},
                    ],
                    "cautions": ["Step 2 deletes files.", 4],
                    "refusal": None,
                }
            )
        )
    )

    answer = await OpenAiScriptExplainer(client()).explain(REQUEST)

    sent = json.loads(route.calls.last.request.content)
    user = sent["messages"][1]["content"]
    assert '"index": 1' in user
    assert "rm -rf /tmp/cache" in user
    assert "APP_ENV" in user
    assert sent["response_format"]["json_schema"]["schema"] == explanation_schema()
    assert answer.summary == "Nginx."
    assert answer.steps == (StepExplanation(0, "Installs nginx."),)
    assert answer.cautions == ("Step 2 deletes files.",)


def test_the_identity_names_the_model() -> None:
    assert OpenAiScriptExplainer(client()).identity == "openai:gpt-4o-mini"
