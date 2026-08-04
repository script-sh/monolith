import uvicorn

from src.app.bootstrap import create_app
from src.app.core.config.settings import get_settings

app = create_app()

if __name__ == "__main__":
    uvicorn.run(app=app, host="0.0.0.0", port=get_settings().backend_port)
