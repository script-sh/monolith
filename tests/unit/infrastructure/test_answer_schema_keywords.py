"""The generation schema must be one every provider's structured outputs accept."""

from __future__ import annotations

import json

from src.app.infrastructure.generation.prompt import analysis_schema, answer_schema

REFUSED_BY_ANTHROPIC = ("propertyNames", "patternProperties")


def test_no_schema_uses_a_keyword_anthropic_refuses() -> None:
    """A `dict[Literal[...], str]` field turns into `propertyNames`; Anthropic answers 400 to the
    whole request, so every generation through OpenRouter's Claude routes failed."""
    for schema in (answer_schema(), analysis_schema()):
        text = json.dumps(schema)
        assert not [keyword for keyword in REFUSED_BY_ANTHROPIC if f'"{keyword}"' in text]
