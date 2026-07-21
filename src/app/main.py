import uvicorn
from fastapi import FastAPI

from src.app.core.config.settings import settings
from src.app.presentation.api.v1.router import router as api_router

app = FastAPI(title="Monolith API")
app.include_router(api_router)

if __name__ == '__main__':
    uvicorn.run(app=app, host="0.0.0.0", port=settings.backend_port)

