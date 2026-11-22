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
        # Longer than Traefik's 90 s idle pool, so a reused connection is never one uvicorn
        # already closed; and a cap per worker, so overload is a 503 rather than an OOM of the
        # 512 MiB container (a body here may be 4 MiB).
        timeout_keep_alive=95,
        limit_concurrency=250,
        backlog=512,
    )


if __name__ == "__main__":
    main()
