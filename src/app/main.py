import uvicorn
from fastapi import FastAPI

from src.app.core.config.settings import get_settings
from src.app.presentation.api.errors.handlers import register_error_handlers
from src.app.presentation.api.lifespan import lifespan
from src.app.presentation.api.v1.router import router as api_router

app = FastAPI(title="Monolith API", lifespan=lifespan)
register_error_handlers(app)
app.include_router(api_router)

if __name__ == "__main__":
    uvicorn.run(app=app, host="0.0.0.0", port=get_settings().backend_port)
