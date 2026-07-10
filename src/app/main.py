import uvicorn
from fastapi import FastAPI

from src.app.core.config.settings import settings


app = FastAPI()

if __name__ == '__main__':
    uvicorn.run(app=app, port=settings.backend_port)
