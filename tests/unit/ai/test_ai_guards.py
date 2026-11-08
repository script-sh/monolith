from __future__ import annotations

import re
from pathlib import Path

import pytest

from src.app.core.config.settings import AiSettings
from src.app.domain.ai.providers import ProviderKind
from src.app.infrastructure.ai.clients import ModelSpec
from src.app.infrastructure.ai.model_clients import PlatformEndpoint

ROOT = Path(__file__).resolve().parents[3]
PROVIDER_IMPORT = re.compile(
    r"^\s*(from|import)\s+(langchain\w*|langsmith|openai|anthropic)\b", re.M
)


@pytest.mark.parametrize(
    "switch",
    ["LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"],
)
def test_any_tracing_switch_stops_startup(monkeypatch: pytest.MonkeyPatch, switch: str) -> None:
    monkeypatch.setenv(switch, "true")

    with pytest.raises(ValueError, match=switch):
        AiSettings(_env_file=None)


def test_tracing_switched_off_explicitly_is_fine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")

    assert AiSettings(_env_file=None).platform_fallback is True


def test_no_inner_module_names_a_model_sdk_even_for_type_checking() -> None:
    offenders = [
        str(path.relative_to(ROOT))
        for layer in ("src/app/domain", "src/app/application")
        for path in (ROOT / layer).rglob("*.py")
        if PROVIDER_IMPORT.search(path.read_text())
    ]

    assert offenders == []


def test_a_printed_model_spec_or_platform_endpoint_shows_no_key() -> None:
    key = "sk-secret-value"
    spec = ModelSpec(
        kind=ProviderKind.OPENAI,
        endpoint="https://api.openai.com/v1",
        key=key,
        model="m",
        max_output_tokens=256,
        timeout_seconds=5,
        pinned=True,
    )

    assert key not in repr(spec)
    assert key not in repr(PlatformEndpoint(None, key))
