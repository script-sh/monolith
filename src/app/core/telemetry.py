from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlsplit

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

if TYPE_CHECKING:
    from fastapi import FastAPI
    from opentelemetry.trace import Span
    from starlette.types import ASGIApp

API: Final = "scriptsh-api"
WORKER: Final = "scriptsh-worker"
JOBS: Final = "scriptsh-jobs"
MCP: Final = "scriptsh-mcp"

_URL_ATTRIBUTES: Final = ("http.url", "url.full")
_TARGET_ATTRIBUTES: Final = ("http.target",)
_QUERY_ATTRIBUTES: Final = ("url.query",)


def tracing(service: str, endpoint: str | None) -> TracerProvider | None:
    if not endpoint:
        return None
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    exporter = OTLPSpanExporter(endpoint=f"{endpoint.rstrip('/')}/v1/traces")
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    return provider


def origin_only(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"


def _strip_server_query(span: Span, scope: dict[str, Any]) -> None:
    if not span.is_recording():
        return
    path = str(scope.get("path", ""))
    for name in _TARGET_ATTRIBUTES:
        span.set_attribute(name, path)
    for name in _QUERY_ATTRIBUTES:
        span.set_attribute(name, "")
    for name in _URL_ATTRIBUTES:
        span.set_attribute(name, path)


def _origin_of_outbound(span: Span, request: Any) -> None:
    if not span.is_recording():
        return
    for name in _URL_ATTRIBUTES:
        span.set_attribute(name, origin_only(str(request.url)))


def instrument(provider: TracerProvider) -> None:
    SQLAlchemyInstrumentor().instrument(tracer_provider=provider)
    RedisInstrumentor().instrument(tracer_provider=provider)
    HTTPXClientInstrumentor().instrument(
        tracer_provider=provider,
        request_hook=_origin_of_outbound,
        async_request_hook=_async_origin_of_outbound,
    )


async def _async_origin_of_outbound(span: Span, request: Any) -> None:
    _origin_of_outbound(span, request)


def instrument_app(app: FastAPI, provider: TracerProvider) -> None:
    FastAPIInstrumentor.instrument_app(
        app, tracer_provider=provider, server_request_hook=_strip_server_query
    )


def instrument_asgi(app: ASGIApp, provider: TracerProvider) -> ASGIApp:
    return OpenTelemetryMiddleware(
        app, tracer_provider=provider, server_request_hook=_strip_server_query
    )


def uninstrument(app: FastAPI | None = None) -> None:
    if app is not None:
        FastAPIInstrumentor.uninstrument_app(app)
    HTTPXClientInstrumentor().uninstrument()
    RedisInstrumentor().uninstrument()
    SQLAlchemyInstrumentor().uninstrument()
