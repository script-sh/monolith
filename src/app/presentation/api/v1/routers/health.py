import asyncio
from typing import Final

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, status
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

router = APIRouter(tags=["health"])
ready_router = APIRouter(tags=["health"], route_class=DishkaRoute)

_PROBE_SECONDS: Final = 1.0


@router.get("/health", summary="Health check")
async def health_check() -> dict[str, str]:
    return {"status": "ok"}


async def _database_answers(engine: AsyncEngine) -> bool:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
    return True


@ready_router.get(
    "/health/ready",
    summary="Readiness: the database and Redis answer",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "A dependency is down."}},
)
async def ready_check(engine: FromDishka[AsyncEngine], redis: FromDishka[Redis]) -> JSONResponse:
    """For monitoring, not for the container health check: `/health` stays dependency-free so a
    database blip does not take the API out of routing."""
    checks = {"database": _database_answers(engine), "redis": redis.ping()}
    results = await asyncio.gather(
        *(asyncio.wait_for(check, _PROBE_SECONDS) for check in checks.values()),
        return_exceptions=True,
    )
    report = {
        name: "ok" if result is True else "unavailable"
        for name, result in zip(checks, results, strict=True)
    }
    healthy = all(state == "ok" for state in report.values())
    return JSONResponse(
        {"status": "ok" if healthy else "unavailable", **report},
        status_code=status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE,
    )
