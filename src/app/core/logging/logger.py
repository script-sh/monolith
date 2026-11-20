from __future__ import annotations

import logging
import sys

from src.app.core.logging.context import current_request_id

_LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s [%(request_id)s]: %(message)s"
_PINNED_LOGGERS = ("openai", "httpx", "httpcore")
_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S%z"


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = current_request_id()
        return True


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(fmt=_LOG_FORMAT, datefmt=_DATE_FORMAT))
    handler.addFilter(RequestIdFilter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())
    pinned = max(logging.INFO, root.level)
    for name in _PINNED_LOGGERS:
        logging.getLogger(name).setLevel(pinned)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
