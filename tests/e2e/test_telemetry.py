"""`SPEED_AND_SIGHT_SPEC.md` SS11-SS13: traces exist when asked for and carry nothing private."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from src.app.bootstrap import create_app
from src.app.core import telemetry
from tests.conftest import settings_for

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration

TOKEN = "Bearer sekrit-token-value"
QUERY = "sekrit-query-value"
HOOK_PATH = "sekrit-hook-path"


@pytest.fixture
def recorded(migrated_url: str, redis_endpoint: tuple[str, int]) -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    telemetry.instrument(provider)
    try:
        yield exporter
    finally:
        telemetry.uninstrument()


def test_without_an_endpoint_nothing_is_installed() -> None:
    assert telemetry.tracing(telemetry.API, None) is None
    assert telemetry.tracing(telemetry.API, "") is None


async def test_spans_cover_the_request_the_database_and_outbound_calls_and_hold_no_secret(
    recorded: InMemorySpanExporter, migrated_url: str, redis_endpoint: tuple[str, int]
) -> None:
    host, port = redis_endpoint
    app = create_app(settings_for(migrated_url, redis_host=host, redis_port=port))
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(recorded))
    telemetry.instrument_app(app, provider)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://testserver"
            ) as client,
        ):
            await client.get(f"/api/v1/catalog?q={QUERY}", headers={"Authorization": TOKEN})
        async with httpx.AsyncClient(timeout=0.5) as outbound:
            with pytest.raises(httpx.HTTPError):
                await outbound.get(f"http://127.0.0.1:9/{HOOK_PATH}?key={QUERY}")
    finally:
        telemetry.uninstrument(app)

    spans = recorded.get_finished_spans()
    recorded_text = " ".join(
        f"{span.name} {key}={value!r}"
        for span in spans
        for key, value in (span.attributes or {}).items()
    )
    kinds = {key.split(".")[0] for span in spans for key in (span.attributes or {})}
    assert {"http", "db"} <= kinds
    assert "127.0.0.1:9" in recorded_text
    for secret in ("sekrit-token-value", QUERY, HOOK_PATH):
        assert secret not in recorded_text
