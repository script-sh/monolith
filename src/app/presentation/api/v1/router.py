from fastapi import APIRouter

from src.app.presentation.api.v1.routers.health import router as health_router

router = APIRouter()
router.include_router(health_router)
