"""The guard that keeps JSON out of a shell.

`/pull` answers plain text for every status, which a `try/except` inside the handler cannot
guarantee: dishka's `inject` wraps the endpoint, and FastAPI solves parameters, both before a
single line of the body runs. A failure in either reaches the app-global handlers, and those
always answer `JSONResponse`. The guard is therefore a route-class override, and this is the
test that it is one.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from src.app.presentation.api.pull.router import PullRoute


@pytest.fixture
def exploding_app() -> FastAPI:
    app = FastAPI()
    app.router.route_class = PullRoute

    @app.get("/boom")
    async def boom() -> str:
        raise RuntimeError("something nobody anticipated")

    return app


async def test_an_unhandled_error_answers_commented_text_rather_than_json(
    exploding_app: FastAPI,
) -> None:
    transport = httpx.ASGITransport(app=exploding_app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        answered = await client.get("/boom")

    assert answered.status_code == 500
    assert answered.headers["content-type"].startswith("text/plain")
    assert answered.text.startswith("#")
    assert "error" not in answered.text or answered.text.lstrip().startswith("#")


async def test_a_validation_failure_is_wrapped_too(exploding_app: FastAPI) -> None:
    """Parameter solving runs inside the route handler the override wraps, so even a typed
    path parameter - which the real route deliberately avoids - could not leak JSON here.
    """

    @exploding_app.get("/typed/{number}")
    async def typed(number: int) -> int:
        return number

    transport = httpx.ASGITransport(app=exploding_app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        answered = await client.get("/typed/not-a-number")

    assert answered.status_code == 500
    assert answered.text.startswith("#")
