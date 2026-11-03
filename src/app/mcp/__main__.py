import uvicorn

from src.app.core.config.settings import get_settings
from src.app.core.logging.logger import configure_logging


def main() -> None:
    configure_logging()
    settings = get_settings()
    uvicorn.run(
        "src.app.mcp.app:create",
        factory=True,
        host="0.0.0.0",
        port=settings.mcp.port,
        workers=settings.mcp.workers,
        proxy_headers=True,
    )


if __name__ == "__main__":
    main()
